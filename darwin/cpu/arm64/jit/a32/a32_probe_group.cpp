// SPDX-License-Identifier: GPL-2.0-or-later
//
// The groups of accesses that one probe of the TLB serves.
//
// Accesses of a block to one base register, in one direction, at constant
// displacements whose span is at most 256 bytes lie in one page unless the
// base is close to a page end. The first of them, the leader, probes the
// page of the span's lowest byte against the tag of its last byte, and a hit
// proves that every byte of every member is in that page: the host pointer of
// the lowest byte is kept in a slot (x21, or [sp, #120], two words the frame
// leaves free), and each later member, a follower, takes its address from it
// without a probe, a page-crossing test or an alignment test its leader's
// proves. A miss that is not a straddle refills for the leader's address (the
// one that may fault); a straddle clears the slot, and each follower then
// probes as an access of its own. See a32_compiler_memory.cpp.
//
// The plan is made before the block is lowered, by one pass over the decoded
// instructions. A group lives while its base register is not written
// (constant writebacks of the base move the displacements of the group),
// and it ends where the block does: at a branch, at a form whose lowering
// returns to the dispatcher, at an exclusive, and at the back edge of a
// host loop. Planning uses fixed storage: it is part of every compilation.

#include "a32_compiler.hpp"

#include "a32_operations.hpp"
#include "a32_transfer.hpp"
#include "a32_vector_operations.hpp"

#include <algorithm>
#include <array>
#include <bit>
#include <cstdint>
#include <cstdlib>

namespace uml::cpu::arm64::jit::a32 {
namespace {

constexpr std::int64_t maximum_span = 256;
constexpr std::int64_t maximum_displacement = 4095;
constexpr std::size_t maximum_groups = maximum_block_instructions;

/* What one instruction does to the addresses of a group. */
struct AccessShape final {
  /* A memory access whose address is the base register's plus `offset`. */
  bool access{};
  bool store{};
  std::uint8_t base{255};
  std::uint16_t bytes{};
  std::uint8_t align{1};
  std::int64_t offset{};
  /* The base register is written back by a constant. */
  bool wback{};
  bool wback_const{};
  std::int64_t delta{};
  /* The core registers the instruction writes, the base's constant
   * writeback not among them. */
  std::uint16_t writes{};
  /* The block ends here, or the lowering returns to the dispatcher. */
  bool ends{};
};

void note_write(std::uint16_t &mask, int reg) noexcept {
  if (reg >= 0 && reg < 15)
    mask |= static_cast<std::uint16_t>(1U << reg);
}

std::int64_t signed_immediate(bool add, std::uint32_t imm) noexcept {
  return add ? static_cast<std::int64_t>(imm) : -static_cast<std::int64_t>(imm);
}

/* The shape of an instruction of the transfer family: what
 * emit_single, emit_pair and emit_multiple lower. */
void shape_of_transfer(const Transfer &t, AccessShape &s) {
  switch (t.kind) {
  case Transfer::Kind::single: {
    const bool over_offset = t.wback && t.register_offset && t.load &&
                             t.t == t.m;
    if (over_offset && (t.n == t.t || t.n == 15U || t.t == 15U)) {
      s.ends = true; // emit_through_helper
      return;
    }
    s.store = !t.load;
    s.bytes = t.bytes;
    s.align = t.ordered ? t.bytes : 1U;
    s.base = t.n;
    if (!t.literal && !t.register_offset && !t.ordered && t.n < 15U &&
        t.bytes > 0U) {
      s.offset = t.index ? signed_immediate(t.add, t.imm) : 0;
      s.access = s.offset >= -maximum_displacement &&
                 s.offset <= maximum_displacement;
      if (t.wback) {
        s.wback = true;
        s.wback_const = true;
        s.delta = signed_immediate(t.add, t.imm);
      }
    } else if (t.wback) {
      s.wback = true;
    }
    if (t.load) {
      if (t.t == 15U)
        s.ends = true;
      else
        note_write(s.writes, t.t);
    }
    return;
  }
  case Transfer::Kind::pair: {
    if (t.wback && t.register_offset && t.load &&
        (t.t == t.m || t.t2 == t.m)) {
      s.ends = true;
      return;
    }
    s.store = !t.load;
    s.bytes = 8;
    s.align = 4;
    s.base = t.n;
    if (!t.literal && !t.register_offset && t.n < 15U) {
      s.offset = t.index ? signed_immediate(t.add, t.imm) : 0;
      s.access = s.offset >= -maximum_displacement &&
                 s.offset <= maximum_displacement;
      if (t.wback) {
        s.wback = true;
        s.wback_const = true;
        s.delta = signed_immediate(t.add, t.imm);
      }
    } else if (t.wback) {
      s.wback = true;
    }
    if (t.load) {
      note_write(s.writes, t.t);
      note_write(s.writes, t.t2);
    }
    return;
  }
  case Transfer::Kind::multiple: {
    const unsigned count = static_cast<unsigned>(
        std::popcount(static_cast<unsigned>(t.registers)));
    const unsigned span = 4U * count;
    s.store = !t.load;
    s.bytes = static_cast<std::uint16_t>(span);
    s.align = 4;
    s.base = t.n;
    switch (t.mode) {
    case Transfer::Mode::ia: s.offset = 0; break;
    case Transfer::Mode::ib: s.offset = 4; break;
    case Transfer::Mode::da:
      s.offset = -static_cast<std::int64_t>(span) + 4;
      break;
    case Transfer::Mode::db: s.offset = -static_cast<std::int64_t>(span); break;
    }
    s.access = t.n < 15U && span > 0U && span <= maximum_span;
    if (t.wback) {
      const bool up = t.mode == Transfer::Mode::ia ||
                      t.mode == Transfer::Mode::ib;
      s.wback = true;
      s.wback_const = true;
      s.delta = up ? static_cast<std::int64_t>(span)
                   : -static_cast<std::int64_t>(span);
    }
    if (t.load) {
      s.writes |= static_cast<std::uint16_t>(t.registers & 0x7fffU);
      if ((t.registers >> 15) & 1U)
        s.ends = true;
    }
    return;
  }
  default:
    // The tables, the exclusives and anything else end the plan.
    s.ends = true;
    return;
  }
}

} // namespace

void A32Compiler::plan_probe_groups() {
  probe_groups_ = {};
  probe_bases_ = {};
  x21_used_ = false;
  grouped_leaders_ = 0;
  grouped_followers_ = 0;
  if (probing_ || single_ || track_direct_stores_ || block_.size() < 2U)
    return;
  const std::size_t n = std::min(block_.size(), maximum_block_instructions);
  if (block_[0].inst.status == aarch32::Status::ok &&
      is_exclusive_op(op_info(block_[0].inst.form).op))
    return;

  struct Group final {
    std::uint16_t start{};
    std::uint16_t end{};
    std::uint16_t members{};
    std::uint8_t base{};
    bool store{};
    std::uint8_t leader_align{1};
    std::int64_t leader_off{};
    std::int64_t min_off{};
    std::int64_t max_end{};
  };
  struct Member final {
    std::int8_t group{-1};
    std::int64_t eff_off{};
    std::int32_t offset{};
    std::uint16_t bytes{};
    std::uint8_t align{1};
  };
  struct Open final {
    bool active{};
    std::uint8_t group{};
    std::int64_t shift{};
  };
  std::array<Group, maximum_groups> groups{};
  std::array<Member, maximum_block_instructions> member{};
  std::size_t group_count = 0;
  std::array<Open, 30> open{}; // fifteen bases, a read and a write each
  const auto key = [](unsigned base, bool store) {
    return static_cast<std::size_t>(base) * 2U + (store ? 1U : 0U);
  };
  const auto close_base = [&](unsigned base) {
    if (base < 15U) {
      open[key(base, false)].active = false;
      open[key(base, true)].active = false;
    }
  };

  const auto saved_count = count_;
  for (std::size_t i = 0; i < n; ++i) {
    const auto &d = block_[i];
    const auto &inst = d.inst;
    const auto &o = inst.operands;
    if (looping_ && i + 1U == block_.size())
      break;
    if (inst.status == aarch32::Status::undefined)
      break;
    if (inst.status == aarch32::Status::nop)
      continue;
    const auto info = op_info(inst.form);
    if (is_exclusive_op(info.op))
      break;
    /* The fall-through of a forward branch that leaves the block on its
     * taken path is dominated by what came before it. */
    if (i + 1U < block_.size() && continues_through(d))
      continue;
    /* Where the lowering returns to the dispatcher, the unit ends. */
    if (is_library_form(inst.form))
      break;

    AccessShape s{};
    switch (info.op) {
    case Op::adc: case Op::add: case Op::and_: case Op::bic:
    case Op::eor: case Op::mov: case Op::mvn: case Op::orn:
    case Op::orr: case Op::rsb: case Op::rsc: case Op::sbc:
    case Op::sub: case Op::adr: case Op::addw: case Op::subw:
    case Op::movw: case Op::movt:
      if (o.d == 15)
        s.ends = true;
      else
        note_write(s.writes, o.d);
      break;
    case Op::cmn: case Op::cmp: case Op::teq: case Op::tst: case Op::it:
    case Op::nop: case Op::dmb: case Op::dsb: case Op::isb:
    case Op::prefetch:
      break;
    case Op::mul: case Op::mla: case Op::mls: case Op::sdiv: case Op::udiv:
    case Op::bfc: case Op::bfi: case Op::sbfx: case Op::ubfx: case Op::clz:
    case Op::rbit: case Op::rev: case Op::rev16: case Op::revsh:
    case Op::sxtb: case Op::sxth: case Op::uxtb: case Op::uxth:
    case Op::sxtab: case Op::sxtah: case Op::uxtab: case Op::uxtah:
    case Op::sxtb16: case Op::uxtb16: case Op::sxtab16: case Op::uxtab16:
    case Op::pkh: case Op::sel: case Op::qadd: case Op::qsub:
    case Op::qdadd: case Op::qdsub: case Op::ssat: case Op::usat:
    case Op::smla_xy: case Op::smul_xy: case Op::smlaw: case Op::smulw:
    case Op::smlad: case Op::smlsd: case Op::smuad: case Op::smusd:
    case Op::smmla: case Op::smmls: case Op::smmul:
      note_write(s.writes, o.d);
      break;
    case Op::parallel:
      if (parallel_through_helper(inst))
        s.ends = true;
      else
        note_write(s.writes, o.d);
      break;
    case Op::umull: case Op::umlal: case Op::smull: case Op::smlal:
    case Op::umaal: case Op::smlal_xy: case Op::smlald: case Op::smlsld:
      note_write(s.writes, o.dLo);
      note_write(s.writes, o.dHi);
      break;
    case Op::library:
      /* CRC32 is the one form of the extensions that writes a core register
       * and lowers inline; the others are left to end the plan. */
      if (extension_of(inst.form) == Ext::crc32)
        note_write(s.writes, o.d);
      else
        s.ends = true;
      break;
    case Op::mrs:
      if (o.read_spsr)
        s.ends = true;
      else
        note_write(s.writes, o.d);
      break;
    case Op::msr:
      if (o.write_spsr)
        s.ends = true;
      break;
    case Op::coprocessor: {
      using aarch32::SysReg;
      switch (inst.sysreg) {
      case SysReg::tpidruro: case SysReg::tpidrurw_read: case SysReg::cntfrq:
        if (o.t != 15)
          note_write(s.writes, o.t);
        break;
      case SysReg::cntvct:
        note_write(s.writes, o.t);
        note_write(s.writes, o.t2);
        break;
      case SysReg::tpidrurw_write: case SysReg::cp15_dsb:
      case SysReg::cp15_dmb: case SysReg::cp15_isb:
        break;
      case SysReg::none:
        s.ends = true;
        break;
      }
      break;
    }
    case Op::ldr: case Op::ldrb: case Op::ldrh: case Op::ldrsb:
    case Op::ldrsh: case Op::ldrd: case Op::ldm: case Op::str: case Op::strb:
    case Op::strh: case Op::strd: case Op::stm: case Op::ldrt: case Op::ldrbt:
    case Op::ldrht: case Op::ldrsbt: case Op::ldrsht: case Op::strt:
    case Op::strbt: case Op::strht: case Op::lda: case Op::ldab:
    case Op::ldah: case Op::stl: case Op::stlb: case Op::stlh: case Op::tb:
      shape_of_transfer(describe_transfer(inst), s);
      break;
    case Op::vector: {
      const auto &v = vector_info(inst.form);
      if (v.mnemonic == VM::none) {
        s.ends = true;
      } else if (v.mnemonic == VM::vldr || v.mnemonic == VM::vstr) {
        const unsigned bytes = static_cast<unsigned>(o.esize) / 8U;
        const bool store = vector_store(v.mnemonic);
        const unsigned base = static_cast<unsigned>(o.n);
        if ((bytes != 4U && bytes != 8U) || (store && base == 15U)) {
          s.ends = true;
          break;
        }
        if (base < 15U) {
          s.access = true;
          s.store = store;
          s.bytes = static_cast<std::uint16_t>(bytes);
          s.align = 4;
          s.base = static_cast<std::uint8_t>(base);
          s.offset = signed_immediate(o.add, static_cast<std::uint32_t>(o.imm32));
        }
      } else if (v.mnemonic == VM::vldm || v.mnemonic == VM::vldmdb ||
                 v.mnemonic == VM::vstm || v.mnemonic == VM::vstmdb ||
                 v.mnemonic == VM::fldmiax || v.mnemonic == VM::fldmdbx ||
                 v.mnemonic == VM::fstmiax || v.mnemonic == VM::fstmdbx) {
        const unsigned base = static_cast<unsigned>(o.n);
        const unsigned regs = static_cast<unsigned>(o.regs);
        const unsigned first = static_cast<unsigned>(o.d);
        const bool single = o.single_regs;
        if (base == 15U || regs == 0U || regs > (single ? 32U : 16U) ||
            first + regs > 32U) {
          s.ends = true;
          break;
        }
        const unsigned bytes = (single ? 4U : 8U) * regs;
        const auto offset = static_cast<std::uint32_t>(o.imm32);
        s.store = vector_store(v.mnemonic);
        s.bytes = static_cast<std::uint16_t>(bytes);
        s.align = 4;
        s.base = static_cast<std::uint8_t>(base);
        s.offset = o.add ? 0 : -static_cast<std::int64_t>(offset);
        s.access = bytes <= maximum_span;
        if (o.wback) {
          s.wback = true;
          s.wback_const = true;
          s.delta = signed_immediate(o.add, offset);
        }
      } else if (v.mnemonic == VM::vld1 || v.mnemonic == VM::vld2 ||
                 v.mnemonic == VM::vld3 || v.mnemonic == VM::vld4 ||
                 v.mnemonic == VM::vst1 || v.mnemonic == VM::vst2 ||
                 v.mnemonic == VM::vst3 || v.mnemonic == VM::vst4) {
        const bool store = vector_store(v.mnemonic);
        const unsigned structs =
            v.mnemonic == VM::vld1 || v.mnemonic == VM::vst1   ? 1U
            : v.mnemonic == VM::vld2 || v.mnemonic == VM::vst2 ? 2U
            : v.mnemonic == VM::vld3 || v.mnemonic == VM::vst3 ? 3U
                                                               : 4U;
        const unsigned base = static_cast<unsigned>(o.n);
        const unsigned ebytes = static_cast<unsigned>(o.ebytes);
        const std::array<unsigned, 4> dregs{
            static_cast<unsigned>(o.d), static_cast<unsigned>(o.d2),
            static_cast<unsigned>(o.d3), static_cast<unsigned>(o.d4)};
        const bool multiple = v.variant == Variant::m;
        const bool lane = v.variant == Variant::one;
        const bool all = v.variant == Variant::a;
        if (base == 15U || (!multiple && !lane && !all) || ebytes == 0U ||
            ebytes > 8U) {
          s.ends = true;
          break;
        }
        unsigned bytes = 0, highest = 0, run = 0;
        if (multiple) {
          if (structs == 1U) {
            run = static_cast<unsigned>(o.regs);
            bytes = 8U * run;
            highest = dregs[0] + run - 1U;
          } else if (structs == 2U) {
            const unsigned pairs = static_cast<unsigned>(o.pairs);
            bytes = 16U * pairs;
            highest = std::max(dregs[0], dregs[1]) + pairs - 1U;
          } else {
            bytes = 8U * structs;
            highest = std::max(std::max(dregs[0], dregs[1]),
                               std::max(dregs[2], dregs[structs - 1U]));
          }
        } else {
          bytes = structs * ebytes;
          for (unsigned k = 0; k < structs; ++k)
            highest = std::max(highest, dregs[k]);
          if (all && structs == 1U) {
            run = static_cast<unsigned>(o.regs);
            highest = dregs[0] + run - 1U;
          }
        }
        if (bytes == 0U || highest > 31U ||
            (multiple && structs == 1U && run > 4U) ||
            (multiple && structs == 2U && o.pairs > 2) ||
            (all && structs == 1U && run != 1U && run != 2U) ||
            (lane && static_cast<unsigned>(o.index_value) * ebytes >= 8U)) {
          s.ends = true;
          break;
        }
        s.store = store;
        s.bytes = static_cast<std::uint16_t>(bytes);
        s.align = o.alignment > 1 ? static_cast<std::uint8_t>(o.alignment) : 1U;
        s.base = static_cast<std::uint8_t>(base);
        s.offset = 0;
        s.access = bytes <= maximum_span;
        if (o.wback) {
          s.wback = true;
          if (!o.register_index) {
            s.wback_const = true;
            s.delta = static_cast<std::int64_t>(bytes);
          }
        }
      } else if (v.mnemonic == VM::vmov) {
        if ((v.variant == Variant::tos || v.variant == Variant::s) &&
            o.to_arm_register)
          note_write(s.writes, o.t);
        else if ((v.variant == Variant::tod || v.variant == Variant::d ||
                  v.variant == Variant::toss || v.variant == Variant::ss) &&
                 o.to_arm_registers) {
          note_write(s.writes, o.t);
          note_write(s.writes, o.t2);
        } else if (v.variant == Variant::sr) {
          note_write(s.writes, o.t);
        }
      } else if (v.mnemonic == VM::vmrs) {
        if (o.t != 15)
          note_write(s.writes, o.t);
      } else if (!v.vfp) {
        /* An Advanced SIMD form of half precision is the library's. */
        count_ = i;
        const bool half = neon_half_precision(v);
        count_ = saved_count;
        if (half)
          s.ends = true;
      }
      break;
    }
    default:
      s.ends = true;
      break;
    }
    if (s.ends)
      break;

    const bool conditional = inst.cond < 14U;
    /* The group of the access, or a new one when the instruction is
     * unconditional. */
    if (s.access) {
      const std::size_t k = key(s.base, s.store);
      if (open[k].active) {
        auto &g = groups[open[k].group];
        const std::int64_t eff = open[k].shift + s.offset;
        const std::int64_t eff_end = eff + s.bytes;
        const std::int64_t lowest = std::min(g.min_off, eff);
        const std::int64_t highest = std::max(g.max_end, eff_end);
        const std::int64_t rel = g.leader_off - lowest;
        /* A member beyond the span stays alone (the group stays open for
         * the next near one). */
        if (highest - lowest <= maximum_span && rel >= 0 &&
            rel <= maximum_span - 1 && lowest >= -maximum_displacement &&
            lowest <= maximum_displacement) {
          g.min_off = lowest;
          g.max_end = highest;
          g.end = static_cast<std::uint16_t>(i);
          ++g.members;
          member[i] = {static_cast<std::int8_t>(open[k].group), eff,
                       static_cast<std::int32_t>(s.offset), s.bytes, s.align};
        }
      } else if (!conditional && group_count < maximum_groups) {
        auto &g = groups[group_count];
        g.start = g.end = static_cast<std::uint16_t>(i);
        g.members = 1;
        g.base = s.base;
        g.store = s.store;
        g.leader_align = s.align;
        g.leader_off = s.offset;
        g.min_off = s.offset;
        g.max_end = s.offset + s.bytes;
        member[i] = {static_cast<std::int8_t>(group_count), s.offset,
                     static_cast<std::int32_t>(s.offset), s.bytes, s.align};
        open[k] = {true, static_cast<std::uint8_t>(group_count), 0};
        ++group_count;
      }
    }
    /* What the instruction does to its base and to the registers it writes
     * after the access. */
    if (s.wback && s.base < 15U) {
      if (s.wback_const && !conditional && ((s.writes >> s.base) & 1U) == 0U) {
        for (const bool store : {false, true}) {
          auto &og = open[key(s.base, store)];
          if (!og.active)
            continue;
          og.shift += s.delta;
          if (og.shift > maximum_displacement || og.shift < -maximum_displacement)
            og.active = false;
        }
      } else {
        close_base(s.base);
      }
    }
    for (unsigned r = 0; r < 15U; ++r)
      if ((s.writes >> r) & 1U)
        close_base(r);
  }
  count_ = saved_count;

  /* The groups with a follower take a slot: two passes of weighted
   * interval scheduling, the first for x21 and the second for [sp, #120],
   * each keeping the most followers among groups whose lives do not
   * overlap. */
  std::array<std::uint8_t, maximum_groups> remaining{};
  std::size_t remaining_count = 0;
  for (std::size_t g = 0; g < group_count; ++g)
    if (groups[g].members >= 2U)
      remaining[remaining_count++] = static_cast<std::uint8_t>(g);
  for (unsigned slot = 0; slot < 2U && remaining_count != 0U; ++slot) {
    /* By end, then start (insertion sort: the count is small). */
    for (std::size_t a = 1; a < remaining_count; ++a) {
      const auto value = remaining[a];
      std::size_t b = a;
      while (b > 0U &&
             (groups[remaining[b - 1U]].end > groups[value].end ||
              (groups[remaining[b - 1U]].end == groups[value].end &&
               groups[remaining[b - 1U]].start > groups[value].start))) {
        remaining[b] = remaining[b - 1U];
        --b;
      }
      remaining[b] = value;
    }
    std::array<std::uint16_t, maximum_groups + 1U> best{};
    std::array<std::uint8_t, maximum_groups> before{};
    std::array<bool, maximum_groups> take{};
    for (std::size_t j = 0; j < remaining_count; ++j) {
      const auto &gj = groups[remaining[j]];
      std::size_t p = 0;
      for (std::size_t k = j; k > 0U; --k)
        if (groups[remaining[k - 1U]].end < gj.start) {
          p = k;
          break;
        }
      before[j] = static_cast<std::uint8_t>(p);
      const auto weight = static_cast<std::uint16_t>(gj.members - 1U);
      if (best[p] + weight > best[j]) {
        best[j + 1U] = static_cast<std::uint16_t>(best[p] + weight);
        take[j] = true;
      } else {
        best[j + 1U] = best[j];
      }
    }
    std::array<bool, maximum_groups> chosen{};
    for (std::size_t j = remaining_count; j > 0U;) {
      if (take[j - 1U]) {
        chosen[j - 1U] = true;
        const auto &g = groups[remaining[j - 1U]];
        const auto group_index = static_cast<std::int8_t>(remaining[j - 1U]);
        if (slot == 0U)
          x21_used_ = true;
        const auto span = static_cast<std::uint16_t>(g.max_end - g.min_off);
        for (std::size_t i = g.start; i <= g.end; ++i) {
          if (member[i].group != group_index)
            continue;
          const bool leader = i == g.start;
          const auto &m = member[i];
          const bool proven =
              !leader && (m.align <= 1U ||
                          (g.leader_align >= m.align &&
                           ((m.eff_off - g.leader_off) &
                            static_cast<std::int64_t>(m.align - 1U)) == 0));
          probe_groups_[i] = {
              .role = leader ? ProbeRole::leader : ProbeRole::follower,
              .slot = static_cast<std::uint8_t>(slot),
              .base = g.base,
              .store = g.store,
              .align_proven = proven,
              .span = span,
              .disp = static_cast<std::uint16_t>(m.eff_off - g.min_off),
              .bytes = m.bytes,
              .offset = m.offset,
          };
          if (leader)
            ++grouped_leaders_;
          else
            ++grouped_followers_;
        }
        /* The base may not be written between the leader and the last
         * follower (audit_probe_write). */
        for (std::size_t i = g.start; i < g.end; ++i)
          probe_bases_[i] |= static_cast<std::uint16_t>(1U << g.base);
        j = before[j - 1U];
      } else {
        --j;
      }
    }
    std::size_t kept = 0;
    for (std::size_t j = 0; j < remaining_count; ++j)
      if (!chosen[j])
        remaining[kept++] = remaining[j];
    remaining_count = kept;
  }
}

void A32Compiler::verify_probe_entry(const ProbeEntry &entry, unsigned base,
                                     bool store, std::size_t bytes,
                                     std::int64_t offset) const {
  if (entry.base != base || entry.store != store || entry.bytes != bytes ||
      entry.offset != offset)
    std::abort(); // the plan and the lowering of the access disagree
}

void A32Compiler::audit_probe_write(unsigned guest) const {
  if (probing_ || planned_write_ || count_ >= probe_bases_.size() || guest >= 15U)
    return;
  if ((probe_bases_[count_] >> guest) & 1U)
    std::abort(); // a write the plan did not expect to a group's base
}

} // namespace uml::cpu::arm64::jit::a32
