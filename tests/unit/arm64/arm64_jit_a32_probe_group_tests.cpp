// SPDX-License-Identifier: GPL-2.0-or-later
/* The accesses of an AArch32 block that share one probe of the TLB (a group:
 * a leader that probes for the span of its group and the followers that take
 * their host pointer from it, cpu/arm64/jit/a32/a32_probe_group.cpp).
 *
 * Every row runs a program whole, as one block, and stepped, an instruction
 * at a time (which is never grouped), from the same registers and memory, and
 * requires the guest state to be identical: the registers, the vectors, the
 * flags, the memory, the instructions retired, and the fault, its address and
 * kind. The plan of the block is checked first, so a row cannot pass because
 * the access it is about was never grouped. The rows that the architecture
 * fixes by hand (a fault's address, which instruction retired) say so as
 * well. A random section runs programs rich in groups the same way. */
#include "arm64_jit_a32_test_support.hpp"
#include "runtime_test_route.hpp"

#include "cpu/arm64/aarch32/semantics_exit_counters.hpp"
#include "memory/tlb.hpp"

#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <string>
#include <utility>
#include <vector>

using namespace uml::emulator::tests;
using namespace uml::emulator::tests::a32;
using ::uml::cpu::ExitReason;

namespace {

namespace jit = ::uml::cpu::arm64::jit;

enum class Isa { a32, t32 };

constexpr std::size_t data_pages = 4;
constexpr std::size_t data_bytes = data_pages * guest_page;
constexpr std::size_t any = ~std::size_t{0};

/* Where the fixture's data pages are seen again: two pages that are next to
 * each other in the guest and not in the host, a page that cannot be written
 * and one that cannot be read, and the top of the address space. */
constexpr std::uint32_t split = 0x5400'0000U;
constexpr std::uint32_t read_only = 0x5200'0000U;
constexpr std::uint32_t write_only = 0x5300'0000U;
constexpr std::uint32_t top = 0xffff'f000U;
constexpr std::uint32_t unmapped = 0x6000'0000U;
/* The address that shares a TLB entry with `data_base`. */
constexpr std::uint32_t evicting =
    data_base + (std::uint32_t{1} << (::uml::memory::tlb_index_bits + 12U));

[[noreturn]] void fail(const char *row, const std::string &what) {
  std::fprintf(stderr, "%s: %s\n", row, what.c_str());
  std::abort();
}

class Random final {
public:
  explicit Random(std::uint64_t seed) : state_{seed | 1U} {}
  std::uint64_t next() {
    state_ ^= state_ << 13;
    state_ ^= state_ >> 7;
    state_ ^= state_ << 17;
    return state_;
  }
  unsigned below(unsigned bound) { return static_cast<unsigned>(next() % bound); }
  bool chance(unsigned percent) { return below(100) < percent; }

private:
  std::uint64_t state_;
};

// ---------------------------------------------------------------------------
// The A32 and T32 words the rows use.

constexpr unsigned always = 14;

[[nodiscard]] std::uint32_t with_cond(std::uint32_t word, unsigned cond) {
  return (word & 0x0fff'ffffU) | cond << 28;
}

/* LDR/STR Rt, [Rn, #+-imm]: offset, pre-indexed with write-back, or
 * post-indexed. `byte` selects LDRB/STRB. */
enum class Mode { offset, pre, post };
[[nodiscard]] std::uint32_t transfer(bool load, bool byte, unsigned rt,
                                     unsigned rn, int imm, Mode mode,
                                     unsigned cond = always) {
  std::uint32_t word = 0x0400'0000U | (load ? 1U << 20 : 0U) |
                       (byte ? 1U << 22 : 0U) | (imm >= 0 ? 1U << 23 : 0U) |
                       rn << 16 | rt << 12 |
                       static_cast<std::uint32_t>(imm >= 0 ? imm : -imm);
  if (mode != Mode::post)
    word |= 1U << 24;
  if (mode == Mode::pre)
    word |= 1U << 21;
  return with_cond(word, cond);
}
[[nodiscard]] std::uint32_t ldr(unsigned rt, unsigned rn, int imm = 0,
                                Mode mode = Mode::offset,
                                unsigned cond = always) {
  return transfer(true, false, rt, rn, imm, mode, cond);
}
[[nodiscard]] std::uint32_t str(unsigned rt, unsigned rn, int imm = 0,
                                Mode mode = Mode::offset,
                                unsigned cond = always) {
  return transfer(false, false, rt, rn, imm, mode, cond);
}
[[nodiscard]] std::uint32_t ldrb(unsigned rt, unsigned rn, int imm = 0,
                                 unsigned cond = always) {
  return transfer(true, true, rt, rn, imm, Mode::offset, cond);
}
/* LDRH, STRH, LDRSB and LDRSH with an eight-bit offset. */
[[nodiscard]] std::uint32_t halfword(unsigned code, unsigned rt, unsigned rn,
                                     int imm, unsigned cond = always) {
  // code: 0 STRH, 1 LDRH, 2 LDRSB, 3 LDRSH.
  const unsigned l = code == 0 ? 0U : 1U;
  const unsigned sh = code == 0 || code == 1 ? 1U : code == 2 ? 2U : 3U;
  const auto magnitude = static_cast<std::uint32_t>(imm >= 0 ? imm : -imm);
  return with_cond(0x0140'0090U | (1U << 24) | (imm >= 0 ? 1U << 23 : 0U) |
                       l << 20 | rn << 16 | rt << 12 | (magnitude >> 4) << 8 |
                       sh << 5 | (magnitude & 15U),
                   cond);
}
/* LDRD and STRD Rt, Rt+1, [Rn, #+-imm]. */
[[nodiscard]] std::uint32_t pair(bool load, unsigned rt, unsigned rn, int imm,
                                 unsigned cond = always) {
  const auto magnitude = static_cast<std::uint32_t>(imm >= 0 ? imm : -imm);
  return with_cond(0x0140'00d0U | (1U << 24) | (imm >= 0 ? 1U << 23 : 0U) |
                       (load ? 0U : 0x20U) | rn << 16 | rt << 12 |
                       (magnitude >> 4) << 8 | (magnitude & 15U),
                   cond);
}
/* LDM and STM in the four modes; `wback` adds the !. */
enum class Block { ia, ib, da, db };
[[nodiscard]] std::uint32_t multiple(bool load, Block block, unsigned rn,
                                     std::uint32_t list, bool wback,
                                     unsigned cond = always) {
  const std::uint32_t p = block == Block::ib || block == Block::db ? 1U << 24 : 0U;
  const std::uint32_t u = block == Block::ia || block == Block::ib ? 1U << 23 : 0U;
  return with_cond(0x0800'0000U | p | u | (wback ? 1U << 21 : 0U) |
                       (load ? 1U << 20 : 0U) | rn << 16 | list,
                   cond);
}
[[nodiscard]] std::uint32_t push(std::uint32_t list) {
  return multiple(false, Block::db, 13, list, true);
}
[[nodiscard]] std::uint32_t pop(std::uint32_t list) {
  return multiple(true, Block::ia, 13, list, true);
}
/* VLDR and VSTR of a D (is_double) or an S register. */
[[nodiscard]] std::uint32_t vtransfer(bool load, bool is_double, unsigned reg,
                                      unsigned rn, int imm,
                                      unsigned cond = always) {
  const auto words = static_cast<std::uint32_t>((imm >= 0 ? imm : -imm) / 4);
  const std::uint32_t vd = is_double ? (reg & 15U) : reg >> 1;
  const std::uint32_t d = is_double ? reg >> 4 : reg & 1U;
  return with_cond(0x0d00'0a00U | (imm >= 0 ? 1U << 23 : 0U) |
                       (load ? 1U << 20 : 0U) | (is_double ? 0x100U : 0U) |
                       d << 22 | rn << 16 | vd << 12 | words,
                   cond);
}
[[nodiscard]] std::uint32_t vldr_d(unsigned d, unsigned rn, int imm,
                                   unsigned cond = always) {
  return vtransfer(true, true, d, rn, imm, cond);
}
[[nodiscard]] std::uint32_t vstr_d(unsigned d, unsigned rn, int imm,
                                   unsigned cond = always) {
  return vtransfer(false, true, d, rn, imm, cond);
}
[[nodiscard]] std::uint32_t vldr_s(unsigned s, unsigned rn, int imm,
                                   unsigned cond = always) {
  return vtransfer(true, false, s, rn, imm, cond);
}
[[nodiscard]] std::uint32_t vstr_s(unsigned s, unsigned rn, int imm,
                                   unsigned cond = always) {
  return vtransfer(false, false, s, rn, imm, cond);
}
/* VLDM and VSTM of D registers: increment after, or decrement before with
 * write-back (VPUSH is the second with r13). */
[[nodiscard]] std::uint32_t vblock(bool load, bool decrement, bool wback,
                                   unsigned rn, unsigned first, unsigned count,
                                   unsigned cond = always) {
  const std::uint32_t p = decrement ? 1U << 24 : 0U;
  const std::uint32_t u = decrement ? 0U : 1U << 23;
  return with_cond(0x0c00'0b00U | p | u | (first >> 4) << 22 |
                       (wback || decrement ? 1U << 21 : 0U) |
                       (load ? 1U << 20 : 0U) | rn << 16 | (first & 15U) << 12 |
                       2U * count,
                   cond);
}
/* VLD1 and VST1 of `count` (1 to 4) D registers with 32-bit elements; rm is
 * 15 (no write-back), 13 (write-back by the size) or a register. */
[[nodiscard]] std::uint32_t vstructure(bool load, unsigned first, unsigned count,
                                       unsigned rn, unsigned rm) {
  const unsigned type = count == 1 ? 7U : count == 2 ? 10U : count == 3 ? 6U : 2U;
  return 0xf400'0000U | (load ? 0x0020'0000U : 0U) | (first >> 4) << 22 |
         rn << 16 | (first & 15U) << 12 | type << 8 | 2U << 6 | rm;
}
[[nodiscard]] std::uint32_t mov(unsigned rd, std::uint32_t imm8,
                                unsigned cond = always) {
  return with_cond(0x03a0'0000U | rd << 12 | imm8, cond);
}
[[nodiscard]] std::uint32_t add(unsigned rd, unsigned rn, std::uint32_t imm8,
                                unsigned cond = always) {
  return with_cond(0x0280'0000U | rn << 16 | rd << 12 | imm8, cond);
}
[[nodiscard]] std::uint32_t sub(unsigned rd, unsigned rn, std::uint32_t imm8,
                                unsigned cond = always) {
  return with_cond(0x0240'0000U | rn << 16 | rd << 12 | imm8, cond);
}
/* VMOV Rt, Sn. */
[[nodiscard]] std::uint32_t vmov_core_s(unsigned rt, unsigned s) {
  return 0xee10'0a10U | (s >> 1) << 16 | (s & 1U) << 7 | rt << 12;
}
/* VMOV Rt, Rt2, Dm. */
[[nodiscard]] std::uint32_t vmov_core_d(unsigned rt, unsigned rt2, unsigned d) {
  return 0xec50'0b10U | rt2 << 16 | rt << 12 | (d >> 4) << 5 | (d & 15U);
}
[[nodiscard]] std::uint32_t vmrs(unsigned rt) { return 0xeef1'0a10U | rt << 12; }
[[nodiscard]] std::uint32_t umull(unsigned lo, unsigned hi, unsigned rn,
                                  unsigned rm) {
  return 0xe080'0090U | hi << 16 | lo << 12 | rm << 8 | rn;
}
[[nodiscard]] std::uint32_t crc32w(unsigned rd, unsigned rn, unsigned rm) {
  return 0xe140'0040U | rn << 16 | rd << 12 | rm;
}
[[nodiscard]] std::uint32_t mrc_tpidruro(unsigned rt) {
  return 0xee1d'0f70U | rt << 12;
}
[[nodiscard]] std::uint32_t vadd_f32(unsigned d, unsigned n, unsigned m) {
  return 0xee30'0a00U | (d & 1U) << 22 | (n >> 1) << 16 | (d >> 1) << 12 |
         (n & 1U) << 7 | (m & 1U) << 5 | (m >> 1);
}
[[nodiscard]] std::uint32_t ldrex(unsigned rt, unsigned rn) {
  return 0xe190'0f9fU | rn << 16 | rt << 12;
}
[[nodiscard]] std::uint32_t lda(unsigned rt, unsigned rn) {
  return 0xe190'0c9fU | rn << 16 | rt << 12;
}
/* B to the instruction `words` words from the next one, and a conditional
 * form. */
[[nodiscard]] std::uint32_t branch(int words, unsigned cond = always) {
  return with_cond(0x0a00'0000U | (static_cast<std::uint32_t>(words) & 0x00ff'ffffU),
                   cond);
}
[[nodiscard]] std::uint32_t bx_lr() { return 0xe12f'ff1eU; }
constexpr std::uint32_t svc = 0xef00'0000U;
constexpr unsigned eq = 0, ne = 1;

/* The 16-bit T32 transfers of r0-r7 with a word offset, and the IT block of
 * one instruction. */
[[nodiscard]] std::uint16_t t_ldr(unsigned rt, unsigned rn, unsigned imm) {
  return static_cast<std::uint16_t>(0x6800U | (imm / 4U) << 6 | rn << 3 | rt);
}
[[nodiscard]] std::uint16_t t_str(unsigned rt, unsigned rn, unsigned imm) {
  return static_cast<std::uint16_t>(0x6000U | (imm / 4U) << 6 | rn << 3 | rt);
}
constexpr std::uint16_t t_it_ne = 0xbf18;
constexpr std::uint16_t t_svc = 0xdf00;

// ---------------------------------------------------------------------------
// A row: a program, the state it starts in, what its plan must be and what is
// fixed by hand.

struct Setup final {
  std::array<std::uint32_t, 15> r{};
  std::uint32_t nzcv{};
  /* The S registers that hold something recognizable at the start. */
  std::vector<std::pair<unsigned, std::uint32_t>> s;
  /* Words that the data holds at the start, by offset from the data. */
  std::vector<std::pair<std::size_t, std::uint32_t>> words;
};

struct Fixed final {
  ExitReason reason{ExitReason::system_call};
  std::size_t retired{any};
  std::uint64_t fault_address{any};
  bool fault_write{};
  bool fault_alignment{};
  /* A register and the value it must hold at the end. */
  std::vector<std::pair<unsigned, std::uint32_t>> regs;
};

struct Case final {
  const char *row;
  Isa isa{Isa::a32};
  std::vector<std::uint32_t> a32;
  std::vector<std::uint16_t> t32;
  Setup setup;
  /* The leaders and the followers the plan must have; -1 for either not
   * checked. */
  long leaders{-1};
  long followers{-1};
  Fixed fixed;
};

struct Outcome final {
  arm64::CpuState cpu;
  ExitReason reason;
  std::size_t retired;
  std::uint64_t fault_address;
  bool fault_write;
  bool fault_alignment;
  std::vector<std::byte> data;
};

void fill_data(Fixture &fixture, const Setup &setup, std::uint64_t seed) {
  Random random{seed};
  std::vector<std::byte> bytes(data_bytes);
  for (auto &byte : bytes)
    byte = static_cast<std::byte>(random.next() >> 24);
  fixture.data_bytes(0, bytes);
  for (const auto &[offset, value] : setup.words)
    fixture.data32(offset, value);
}

[[nodiscard]] arm64::CpuState make_task(const Case &c, std::uint64_t seed) {
  auto cpu = Fixture::task(c.isa == Isa::t32);
  Random random{seed ^ 0x5eedU};
  for (unsigned q = 0; q < 16; ++q)
    for (unsigned lane = 0; lane < 4; ++lane) {
      const auto value = static_cast<std::uint32_t>(random.next());
      std::memcpy(cpu.vectors[q].bytes.data() + 4U * lane, &value, 4);
    }
  for (unsigned i = 0; i < 15; ++i)
    cpu.registers[i] = c.setup.r[i];
  for (const auto &[index, value] : c.setup.s)
    std::memcpy(cpu.vectors[index / 4U].bytes.data() + 4U * (index % 4U), &value, 4);
  cpu.nzcv = c.setup.nzcv;
  return cpu;
}

[[nodiscard]] Outcome execute(Fixture &fixture, const Case &c, bool stepped,
                              std::uint64_t seed) {
  fill_data(fixture, c.setup, seed);
  auto cpu = make_task(c, seed);
  Outcome out{cpu, ExitReason::single_step, 0, 0, false, false, {}};
  if (stepped) {
    for (unsigned step = 0; step < 4096; ++step) {
      const auto result = fixture.run(cpu, 1, true);
      out.retired += result.retired_instructions;
      out.reason = result.reason;
      if (result.reason == ExitReason::memory_fault) {
        out.fault_address = result.fault.address;
        out.fault_write = result.fault.access == ::uml::memory::MemoryAccess::write;
        out.fault_alignment = result.fault.alignment;
      }
      if (out.reason != ExitReason::single_step)
        break;
    }
  } else {
    const auto result = fixture.run(cpu, 4096);
    out.retired = result.retired_instructions;
    out.reason = result.reason;
    if (result.reason == ExitReason::memory_fault) {
      out.fault_address = result.fault.address;
      out.fault_write = result.fault.access == ::uml::memory::MemoryAccess::write;
      out.fault_alignment = result.fault.alignment;
    }
  }
  out.cpu = cpu;
  out.data = fixture.read_data(0, data_bytes);
  return out;
}

void same(const Case &c, std::uint64_t seed, const Outcome &whole,
          const Outcome &stepped) {
  char text[256];
  const auto bad = [&](const char *what) {
    std::snprintf(text, sizeof text,
                  "seed %llx: %s (whole: reason %d retired %zu fault %llx, "
                  "stepped: reason %d retired %zu fault %llx)",
                  static_cast<unsigned long long>(seed), what,
                  static_cast<int>(whole.reason), whole.retired,
                  static_cast<unsigned long long>(whole.fault_address),
                  static_cast<int>(stepped.reason), stepped.retired,
                  static_cast<unsigned long long>(stepped.fault_address));
    fail(c.row, text);
  };
  if (whole.reason != stepped.reason)
    bad("exit reason");
  if (whole.retired != stepped.retired)
    bad("instructions retired");
  if (whole.reason == ExitReason::memory_fault &&
      (whole.fault_address != stepped.fault_address ||
       whole.fault_write != stepped.fault_write ||
       whole.fault_alignment != stepped.fault_alignment))
    bad("fault");
  if (whole.cpu.pc != stepped.cpu.pc)
    bad("program counter");
  if (whole.cpu.nzcv >> 28 != stepped.cpu.nzcv >> 28)
    bad("flags");
  for (unsigned i = 0; i < 15; ++i)
    if (whole.cpu.registers[i] != stepped.cpu.registers[i]) {
      std::snprintf(text, sizeof text, "r%u whole %llx stepped %llx", i,
                    static_cast<unsigned long long>(whole.cpu.registers[i]),
                    static_cast<unsigned long long>(stepped.cpu.registers[i]));
      bad(text);
    }
  for (unsigned q = 0; q < 16; ++q)
    if (whole.cpu.vectors[q].bytes != stepped.cpu.vectors[q].bytes) {
      std::snprintf(text, sizeof text, "q%u", q);
      bad(text);
    }
  if (whole.data != stepped.data) {
    std::size_t at = 0;
    while (whole.data[at] == stepped.data[at])
      ++at;
    std::snprintf(text, sizeof text, "memory differs at +%zx", at);
    bad(text);
  }
}

void fixed(const Case &c, const Outcome &out) {
  char text[200];
  const auto &f = c.fixed;
  if (out.reason != f.reason) {
    std::snprintf(text, sizeof text, "exit reason %d, expected %d",
                  static_cast<int>(out.reason), static_cast<int>(f.reason));
    fail(c.row, text);
  }
  if (f.retired != any && out.retired != f.retired) {
    std::snprintf(text, sizeof text, "retired %zu, expected %zu", out.retired,
                  f.retired);
    fail(c.row, text);
  }
  if (f.reason == ExitReason::memory_fault) {
    if (f.fault_address != any && out.fault_address != f.fault_address) {
      std::snprintf(text, sizeof text, "fault address %llx, expected %llx",
                    static_cast<unsigned long long>(out.fault_address),
                    static_cast<unsigned long long>(f.fault_address));
      fail(c.row, text);
    }
    if (out.fault_write != f.fault_write)
      fail(c.row, "fault access");
    if (out.fault_alignment != f.fault_alignment)
      fail(c.row, "fault kind");
  }
  for (const auto &[reg, value] : f.regs)
    if (static_cast<std::uint32_t>(out.cpu.registers[reg]) != value) {
      std::snprintf(text, sizeof text, "r%u is %08x, expected %08x", reg,
                    static_cast<std::uint32_t>(out.cpu.registers[reg]), value);
      fail(c.row, text);
    }
}

[[nodiscard]] std::vector<std::byte> program_bytes(const Case &c) {
  std::vector<std::byte> bytes;
  if (c.isa == Isa::a32) {
    bytes.resize(4 * (c.a32.size() + 1));
    std::memcpy(bytes.data(), c.a32.data(), 4 * c.a32.size());
    const std::uint32_t end = svc;
    std::memcpy(bytes.data() + 4 * c.a32.size(), &end, 4);
  } else {
    bytes.resize(2 * (c.t32.size() + 1));
    std::memcpy(bytes.data(), c.t32.data(), 2 * c.t32.size());
    const std::uint16_t end = t_svc;
    std::memcpy(bytes.data() + 2 * c.t32.size(), &end, 2);
  }
  return bytes;
}

void place(Fixture &fixture, const Case &c) {
  const auto bytes = program_bytes(c);
  if (c.isa == Isa::a32) {
    for (std::size_t i = 0; i < bytes.size() / 4; ++i) {
      std::uint32_t word;
      std::memcpy(&word, bytes.data() + 4 * i, 4);
      fixture.code32(4 * i, {word});
    }
  } else {
    for (std::size_t i = 0; i < bytes.size() / 2; ++i) {
      std::uint16_t half;
      std::memcpy(&half, bytes.data() + 2 * i, 2);
      fixture.code16(2 * i, {half});
    }
  }
}

[[nodiscard]] std::uint64_t key_of(Isa isa) {
  return isa == Isa::t32 ? key::t32_key(code_base) : key::a32_key(code_base);
}

/* The plan of the program. */
void check_plan(const Case &c, std::size_t &leaders, std::size_t &followers) {
  const auto bytes = program_bytes(c);
  const auto compiled = jit::testing::compile_a32_block(key_of(c.isa), bytes);
  leaders = compiled.grouped_leaders;
  followers = compiled.grouped_followers;
  char text[160];
  if ((c.leaders >= 0 && static_cast<long>(leaders) != c.leaders) ||
      (c.followers >= 0 && static_cast<long>(followers) != c.followers)) {
    std::snprintf(text, sizeof text,
                  "plan has %zu leaders and %zu followers, expected %ld and %ld",
                  leaders, followers, c.leaders, c.followers);
    fail(c.row, text);
  }
}

constexpr unsigned long generation_base = 0x1a32'0900;
unsigned long next_generation = generation_base;

/* A fixture with the extra views of the data that the rows use. */
struct World final {
  Fixture fixture;
  explicit World(unsigned long generation)
      : fixture{generation, 1, data_pages} {
    fixture.map_data_alias(split, 0);
    fixture.map_data_alias(split + guest_page, 2);
    fixture.map_data_alias(read_only, 1, PROT_READ);
    fixture.map_data_alias(write_only, 1, PROT_WRITE);
    fixture.map_data_alias(top, 0);
    fixture.map_data_alias(top - guest_page, 1);
    fixture.map_data_alias(evicting, 3);
  }
};

std::unique_ptr<World> the_world;

World &world() {
  if (!the_world)
    the_world = std::make_unique<World>(next_generation++);
  return *the_world;
}

/* Runs the row: its plan, whole and stepped over three seeds of data. */
void run(const Case &c, unsigned seeds = 3) {
  auto &fixture = world().fixture;
  place(fixture, c);
  std::size_t leaders = 0, followers = 0;
  check_plan(c, leaders, followers);
  for (unsigned round = 0; round < seeds; ++round) {
    const std::uint64_t seed = 0x9e37'79b9'7f4aULL * (round + 1U);
    const auto whole = execute(fixture, c, false, seed);
    const auto stepped = execute(fixture, c, true, seed);
    same(c, seed, whole, stepped);
    if (round == 0)
      fixed(c, whole);
  }
}

Case a32_case(const char *row, std::vector<std::uint32_t> words, Setup setup,
              long leaders, long followers, Fixed fixed_state = {}) {
  Case c;
  c.row = row;
  c.a32 = std::move(words);
  c.setup = std::move(setup);
  c.leaders = leaders;
  c.followers = followers;
  c.fixed = std::move(fixed_state);
  return c;
}

Case t32_case(const char *row, std::vector<std::uint16_t> halves, Setup setup,
              long leaders, long followers, Fixed fixed_state = {}) {
  Case c;
  c.row = row;
  c.isa = Isa::t32;
  c.t32 = std::move(halves);
  c.setup = std::move(setup);
  c.leaders = leaders;
  c.followers = followers;
  c.fixed = std::move(fixed_state);
  return c;
}

/* A starting state with the base registers set. */
Setup with_bases(std::uint32_t r0, std::uint32_t r13 = data_base + 0x800U,
                 std::uint32_t r1 = data_base + 0x400U) {
  Setup setup;
  for (unsigned i = 0; i < 15; ++i)
    setup.r[i] = 0xdead'0000U | i << 4 | i;
  setup.r[0] = r0;
  setup.r[1] = r1;
  setup.r[13] = r13;
  return setup;
}

Fixed memory_fault_at(std::uint64_t address, std::size_t retired,
                                bool write = false) {
  Fixed f;
  f.reason = ExitReason::memory_fault;
  f.fault_address = address;
  f.retired = retired;
  f.fault_write = write;
  return f;
}

// ---------------------------------------------------------------------------
// The rows (hazards of the design, by number).

/* 1. A span that ends exactly at the end of its page is one probe, and one
 * that does not fit in 256 bytes is no group. */
void exact_fit() {
  run(a32_case("1 span 256", {ldr(1, 0), ldr(2, 0, 252), ldr(3, 0, 128)},
               with_bases(data_base + 0xf00U), 1, 2));
  run(a32_case("1 span 16", {ldr(1, 0), ldr(2, 0, 12)},
               with_bases(data_base + 0xff0U), 1, 1));
  run(a32_case("1 span 260", {ldr(1, 0), ldr(2, 0, 256)},
               with_bases(data_base + 0xe00U), 0, 0));
  run(t32_case("1 T32 stores", {t_str(1, 0, 0), t_str(2, 0, 124), t_str(3, 0, 60)},
               with_bases(data_base + 0xf00U), 1, 2));
  run(t32_case("1 T32 span 256", {t_ldr(1, 0, 0), t_ldr(2, 0, 124), t_ldr(3, 0, 60)},
               with_bases(data_base + 0xf00U), 1, 2));
}

/* 2. A group across two pages that are not next to each other in the host,
 * with the leader on the first page or the second, in each slot. */
void straddle() {
  const auto edge = split + 0xff8U;
  run(a32_case("2 leader low", {ldr(1, 0), ldr(2, 0, 16), ldr(3, 0, 20)},
               with_bases(edge), 1, 2));
  run(a32_case("2 leader high", {ldr(1, 0, 16), ldr(2, 0), ldr(3, 0, 4)},
               with_bases(edge), 1, 2));
  run(a32_case("2 stores", {str(1, 0), str(2, 0, 16), str(3, 0, 20)},
               with_bases(edge), 1, 2));
  run(a32_case("2 slot one",
               {ldr(4, 0), str(1, 13), ldr(5, 0, 4), str(2, 13, 16),
                ldr(6, 0, 8), str(3, 13, 20)},
               with_bases(edge, edge), 2, 4));
  run(t32_case("2 T32", {t_ldr(1, 0, 0), t_ldr(2, 0, 16), t_ldr(3, 0, 20)},
               with_bases(edge), 1, 2));
  // The last byte of the span is the first of the next page.
  run(a32_case("2 last byte alone", {ldr(1, 0), ldrb(2, 0, 8)},
               with_bases(edge), 1, 1));
}

/* 3. A leader that itself crosses a page inside a group that straddles. */
void leader_crosses() {
  for (const auto base : {split + 0xffcU, data_base + 0xffcU}) {
    run(a32_case("3 vldr", {vldr_d(0, 0, 0), vldr_d(1, 0, 8)}, with_bases(base),
                 1, 1));
    run(a32_case("3 vldr store", {vstr_d(0, 0, 0), vstr_d(1, 0, 8)},
                 with_bases(base), 1, 1));
    run(a32_case("3 vld1", {vstructure(true, 0, 2, 0, 15), vldr_d(3, 0, 16)},
                 with_bases(base), 1, 1));
    run(a32_case("3 ldr", {ldr(1, 0, 2), ldr(2, 0, 6)}, with_bases(base), 1, 1));
    run(a32_case("3 ldm", {multiple(true, Block::ia, 0, 0x00f0U, false),
                           ldr(2, 0, 20)},
                 with_bases(base), 1, 1));
  }
}

/* 4 and 5. A load and a store of one base are not a group: the page that
 * cannot be written (read) faults at the access that needs the permission. */
void permissions() {
  run(a32_case("4 read then write", {ldr(1, 0), str(2, 0, 4)},
               with_bases(read_only + 0x10U), 0, 0,
               memory_fault_at(read_only + 0x14U, 1, true)));
  run(a32_case("5 write then read", {str(2, 0), ldr(1, 0, 4)},
               with_bases(write_only + 0x10U), 0, 0,
               memory_fault_at(write_only + 0x14U, 1)));
  run(a32_case("4 loads", {ldr(1, 0), ldr(2, 0, 4), ldr(3, 0, 8)},
               with_bases(read_only + 0x10U), 1, 2));
  run(a32_case("5 stores", {str(1, 0), str(2, 0, 4), str(3, 0, 8)},
               with_bases(write_only + 0x10U), 1, 2));
}

/* 6. The leader faults at its own address, though the lowest byte of the
 * group is another. */
void leader_fault_address() {
  run(a32_case("6 unmapped", {ldr(1, 0, 32), ldr(2, 0)},
               with_bases(unmapped), 1, 1,
               memory_fault_at(unmapped + 32U, 0)));
  run(a32_case("6 follower below", {ldr(1, 0, 32), ldr(2, 0)},
               with_bases(data_base - 16U), 1, 1,
               memory_fault_at(data_base - 16U, 1)));
  // The page is not in the TLB yet, and the lowest byte of the group is below
  // the leader's.
  run(a32_case("6 leader above", {ldr(1, 0, 32), ldr(2, 0), ldr(3, 0, 16)},
               with_bases(evicting + 0x100U), 1, 2));
}

/* 7. A push that completes and the vector push below it that faults. */
void stack_guard() {
  Fixed f = memory_fault_at(data_base - 16U, 1, true);
  f.regs = {{13, data_base}};
  auto setup = with_bases(data_base, data_base + 0x10U);
  run(a32_case("7 push then vpush",
               {push(0x00f0U), vblock(false, true, true, 13, 8, 2)}, setup, 1,
               1, f));
}

/* 8. A write-back and a load that completed are visible at the fault of the
 * next access. */
void fault_after_writeback() {
  Fixed f = memory_fault_at(data_base + data_bytes, 1);
  f.regs = {{0, data_base + static_cast<std::uint32_t>(data_bytes)}};
  run(a32_case("8 post-indexed", {ldr(1, 0, 16, Mode::post), ldr(2, 0)},
               with_bases(data_base + static_cast<std::uint32_t>(data_bytes) - 16U),
               1, 1, f));
  run(a32_case("8 pre-indexed", {ldr(1, 0, 16, Mode::pre), ldr(2, 0, 4)},
               with_bases(data_base + static_cast<std::uint32_t>(data_bytes) - 20U),
               1, 1, memory_fault_at(data_base + data_bytes, 1)));
}

/* 9. The addresses of a group that wraps past 4 GiB are each their own. */
void address_wrap() {
  run(a32_case("9 wrap up", {ldr(1, 0), ldr(2, 0, 8)}, with_bases(0xffff'fff8U),
               1, 1, memory_fault_at(0, 1)));
  run(a32_case("9 wrap down", {ldr(1, 0, -8), ldr(2, 0)}, with_bases(4), 1, 1,
               memory_fault_at(4, 1)));
  run(a32_case("9 top", {ldr(1, 0), ldr(2, 0, 4), ldr(3, 0, 8)},
               with_bases(0xffff'fff0U), 1, 2));
}

/* 10. An access that must be aligned and is not faults as an alignment fault,
 * where the group's page is and where it is not. */
void alignment_fault() {
  Fixed f = memory_fault_at(data_base + 0x105U, 1);
  f.fault_alignment = true;
  run(a32_case("10 mapped", {ldrb(1, 0), vldr_s(0, 0, 4)},
               with_bases(data_base + 0x101U), 1, 1, f));
  Fixed g = memory_fault_at(data_base + 0x1001U, 1);
  g.fault_alignment = true;
  run(a32_case("10 straddle", {ldrb(1, 0), vldr_s(0, 0, 4)},
               with_bases(data_base + 0xffdU), 1, 1, g));
  Fixed h = memory_fault_at(data_base + data_bytes + 1U, 1);
  h.fault_alignment = true;
  run(a32_case("10 unmapped neighbour", {ldrb(1, 0), vldr_s(0, 0, 4)},
               with_bases(data_base + static_cast<std::uint32_t>(data_bytes) - 3U),
               1, 1, h));
}

/* 11. The leader's alignment proves a follower's only when the distance
 * between them keeps it. */
void alignment_distance() {
  Fixed f = memory_fault_at(data_base + 0x102U, 2);
  f.fault_alignment = true;
  run(a32_case("11 odd distance",
               {vldr_s(0, 0, 0), ldr(1, 0, 2, Mode::post), vldr_s(1, 0, 0)},
               with_bases(data_base + 0x100U), -1, -1, f));
  run(a32_case("11 even distance", {vldr_s(0, 0, 0), vldr_s(1, 0, 4), vldr_d(1, 0, 8)},
               with_bases(data_base + 0x100U), 1, 2));
}

/* 12. Whatever writes the base ends the group: a load into it, a load of a
 * list that holds it, a move from a vector register, a multiply, a CRC, a
 * coprocessor read, a conditional add, a post-indexed structure load. */
void base_kills() {
  const auto base = data_base + 0x200U;
  const auto pointer = data_base + 0x600U;
  Fixed faults;
  faults.reason = ExitReason::memory_fault;
  const auto kill = [&](const char *row, std::uint32_t killer, Setup setup,
                        long leaders = 1, long followers = 1,
                        Fixed state = {}) {
    run(a32_case(row, {ldr(1, 0), killer, ldr(2, 0, 4), ldr(3, 0, 8)},
                 std::move(setup), leaders, followers, std::move(state)));
  };
  {
    auto setup = with_bases(base);
    setup.words = {{0x204, pointer}};
    run(a32_case("12 ldr into base", {ldr(1, 0), ldr(0, 0, 4), ldr(2, 0, 4), ldr(3, 0, 8)},
                 setup, 2, 2));
  }
  {
    auto setup = with_bases(base);
    setup.words = {{0x200, pointer}};
    run(a32_case("12 ldm with base",
                 {ldr(5, 0), multiple(true, Block::ia, 0, 0x0003U, false),
                  ldr(2, 0, 4), ldr(3, 0, 8)},
                 setup, 2, 2));
  }
  {
    auto setup = with_bases(base);
    setup.s = {{0, pointer}};
    kill("12 vmov from s", vmov_core_s(0, 0), setup);
  }
  {
    auto setup = with_bases(base);
    setup.s = {{0, pointer}, {1, 7}};
    kill("12 vmov from d", vmov_core_d(0, 4, 0), setup);
  }
  kill("12 vmrs", vmrs(0), with_bases(base), 1, 1, faults);
  {
    auto setup = with_bases(base);
    setup.r[5] = pointer;
    setup.r[6] = 1;
    kill("12 umull", umull(0, 4, 5, 6), setup);
  }
  kill("12 crc32", crc32w(0, 5, 6), with_bases(base), 1, 1, faults);
  kill("12 mrc", mrc_tpidruro(0), with_bases(base), 1, 1, faults);
  {
    auto setup = with_bases(base);
    setup.nzcv = 0;
    kill("12 addne taken", add(0, 0, 4, ne), setup);
    setup.nzcv = flag_z;
    kill("12 addne skipped", add(0, 0, 4, ne), setup);
  }
  {
    // The structure load is a member of the first group, and the register
    // post-index moves the base by a register.
    auto setup = with_bases(base);
    setup.r[2] = 4;
    kill("12 vld1 register index", vstructure(true, 0, 1, 0, 2), setup, 2, 2);
  }
  kill("12 mov", mov(0, 0x40), with_bases(base), 1, 1, faults);
}

/* 13. A conditional follower of an unconditional leader, in both arms, and a
 * conditional access that cannot lead. */
void conditional() {
  const auto edge = data_base + static_cast<std::uint32_t>(data_bytes) - 8U;
  for (const auto flags : {std::uint32_t{0}, flag_z}) {
    auto setup = with_bases(edge);
    setup.nzcv = flags;
    Fixed faults;
    faults.reason = ExitReason::memory_fault;
    run(a32_case("13 conditional followers",
                 {ldr(1, 0), ldr(2, 0, 16, Mode::offset, ne),
                  ldr(3, 0, 24, Mode::offset, eq), ldr(4, 0, 4)},
                 setup, 1, 3, faults));
    // The arm that is skipped is the one that would fault.
    Fixed skipped;
    if (flags == 0U) {
      skipped.reason = ExitReason::memory_fault;
      skipped.fault_address = edge + 16U;
      skipped.retired = 1;
    }
    run(a32_case("13 skipped arm",
                 {ldr(1, 0), ldr(2, 0, 16, Mode::offset, ne), ldr(4, 0, 4)},
                 setup, 1, 2, skipped));
    auto inside = with_bases(data_base + 0x100U);
    inside.nzcv = flags;
    run(a32_case("13 conditional inside",
                 {ldr(1, 0), ldr(2, 0, 4, Mode::offset, ne), ldr(3, 0, 8, Mode::offset, eq)},
                 inside, 1, 2));
  }
  run(a32_case("13 conditional leader",
               {ldr(1, 0, 0, Mode::offset, ne), ldr(2, 0, 4), ldr(3, 0, 8)},
               with_bases(data_base + 0x100U), 1, 1));
  run(t32_case("13 IT block",
               {t_ldr(1, 0, 0), t_it_ne, t_ldr(2, 0, 4), t_ldr(3, 0, 8)},
               with_bases(data_base + 0x100U), 1, 2));
}

/* 14. The linked exits of a block that uses the link selector's register put
 * it back; a block without groups does not. */
void link_selector() {
  const std::uint32_t reload = 0x3940'6275U; // ldrb w21, [x19, #24]
  const auto words_of = [&](const Case &c, bool linked) {
    const auto bytes = program_bytes(c);
    const auto compiled = linked
                              ? jit::testing::compile_a32_linked_block(
                                    key_of(c.isa), bytes)
                              : jit::testing::compile_a32_block(key_of(c.isa), bytes);
    return std::count(compiled.code.words.begin(), compiled.code.words.end(),
                      reload);
  };
  const auto direct = a32_case("14 direct", {ldr(1, 0), ldr(2, 0, 4), branch(2)},
                               with_bases(data_base), 1, 1);
  const auto indirect = a32_case("14 indirect", {ldr(1, 0), ldr(2, 0, 4), bx_lr()},
                                 with_bases(data_base), 1, 1);
  const auto plain = a32_case("14 no group", {ldr(1, 0), ldr(2, 1, 4), branch(2)},
                              with_bases(data_base), 0, 0);
  if (words_of(direct, true) == 0)
    fail("14 direct", "the link selector is not put back");
  if (words_of(indirect, true) == 0)
    fail("14 indirect", "the link selector is not put back");
  if (words_of(plain, true) != 0)
    fail("14 no group", "a block without a group puts the link selector back");
  /* The runs: a counted host loop and a side exit, in blocks that link. */
  {
    auto setup = with_bases(data_base + 0x100U);
    setup.r[3] = 6;
    run(a32_case("14 loop",
                 {ldr(1, 0), ldr(2, 0, 4), str(4, 13), str(5, 13, 4),
                  sub(3, 3, 1) | (1U << 20), branch(-7, ne)},
                 setup, 2, 2));
    for (const auto flags : {std::uint32_t{0}, flag_z}) {
      setup.nzcv = flags;
      run(a32_case("14 side exit",
                   {ldr(1, 0), ldr(2, 0, 4), branch(1, eq), ldr(3, 0, 8),
                    ldr(4, 0, 12)},
                   setup, 1, 3));
    }
  }
}

/* 15. The block compiled while another vCPU holds a reservation is never
 * grouped. */
void tracked() {
  const auto c = a32_case("15 tracked", {str(1, 0), str(2, 0, 4), str(3, 0, 8)},
                          with_bases(data_base + 0x100U), 1, 2);
  const auto compiled =
      jit::testing::compile_a32_tracked_block(key_of(Isa::a32), program_bytes(c));
  if (compiled.grouped_leaders != 0 || compiled.grouped_followers != 0)
    fail(c.row, "a store-tracked block has a group");
  run(c);
}

/* 16. Exclusives and ordered accesses never group. */
void exclusives_and_ordered() {
  run(a32_case("16 first exclusive", {ldrex(4, 0), ldr(1, 0), ldr(2, 0, 4)},
               with_bases(data_base + 0x100U), 0, 0));
  run(a32_case("16 ends at exclusive", {ldr(1, 0), ldr(2, 0, 4), ldrex(3, 0), ldr(4, 0, 8)},
               with_bases(data_base + 0x100U), 1, 1));
  run(a32_case("16 ordered", {ldr(1, 0), lda(3, 0), ldr(2, 0, 4)},
               with_bases(data_base + 0x100U), 1, 1));
}

/* 17. The leader's entry is evicted by another access, and a follower still
 * reads through the pointer it left: the second group is in a page that
 * takes the first one's entry. A leader above its group's lowest byte is
 * filled from the page's miss as well. */
void eviction() {
  auto setup = with_bases(data_base + 0x100U, data_base + 0x800U, evicting + 0x40U);
  run(a32_case("17 eviction",
               {ldr(8, 0), ldr(5, 1), ldr(9, 0, 4), ldr(6, 1, 4), ldr(10, 0, 8)},
               setup, 2, 3));
  run(a32_case("17 eviction store",
               {str(8, 0), str(5, 1), str(9, 0, 4), str(6, 1, 4), str(10, 0, 8)},
               setup, 2, 3));
  run(a32_case("17 leader above",
               {ldr(8, 0, 8), ldr(5, 1, 8), ldr(9, 0), ldr(6, 1), ldr(10, 0, 4),
                ldr(7, 1, 4)},
               setup, 2, 4));
  run(a32_case("17 leader above alone", {ldr(8, 0, 8), ldr(9, 0), ldr(10, 0, 4)},
               setup, 1, 2));
}

/* 18. An access far from its group's span does not break the group. */
void outlier() {
  run(a32_case("18 outlier", {ldr(1, 0), ldr(2, 0, 3168), ldr(3, 0, 4)},
               with_bases(data_base + 0x100U), 1, 1));
}

/* 19. Two groups at once, each in its own slot, with each hitting or
 * straddling. */
void two_slots() {
  const auto low = split + 0x100U;
  const auto edge = split + 0xff8U;
  for (const auto a : {low, edge})
    for (const auto b : {low, edge}) {
      run(a32_case("19 two slots",
                   {ldr(4, 0), str(1, 13), ldr(5, 0, 4), str(2, 13, 4),
                    ldr(6, 0, 8), str(3, 13, 8), ldr(7, 0, 24), str(8, 13, 24),
                    ldr(9, 0, 20)},
                   with_bases(a, b), 2, 7));
    }
}

/* 20. The S registers a load of a group leaves in shadows are the ones the
 * arithmetic after it reads. */
void s_shadows() {
  for (const auto base : {data_base + 0x100U, split + 0xffcU, split + 0xff8U})
    run(a32_case("20 s shadows",
                 {vldr_s(0, 0, 0), vldr_s(1, 0, 4), vadd_f32(2, 0, 1),
                  vstr_s(2, 0, 8), vldr_s(3, 0, 12)},
                 with_bases(base), 1, 2));
}

/* 21. A straddling group stays in the translation: a load that crosses a
 * page, as leader or as follower, is staged as it would be ungrouped, and
 * nothing in the group takes the library once the pages are in the TLB. */
void library_exits() {
  namespace aarch32 = ::uml::cpu::arm64::aarch32;
  const auto stays_inline = [](const Case &c) {
    auto &fixture = world().fixture;
    place(fixture, c);
    std::size_t leaders = 0, followers = 0;
    check_plan(c, leaders, followers);
    const std::uint64_t seed = 0x1ee7ULL;
    const auto first = execute(fixture, c, false, seed);
    aarch32::reset_a32_library_exits();
    aarch32::count_a32_library_exits(true);
    const auto again = execute(fixture, c, false, seed);
    const auto exits = aarch32::a32_library_exit_total();
    aarch32::count_a32_library_exits(false);
    same(c, seed, again, first);
    if (exits != 0) {
      char text[80];
      std::snprintf(text, sizeof text, "%llu library exits",
                    static_cast<unsigned long long>(exits));
      fail(c.row, text);
    }
  };
  stays_inline(a32_case("21 crossing follower",
                        {ldr(1, 0), vldr_d(1, 0, 12), ldr(3, 0, 24)},
                        with_bases(split + 0xff0U), 1, 2));
  stays_inline(a32_case("21 crossing structure",
                        {ldr(1, 0, -12), vstructure(true, 0, 2, 0, 15)},
                        with_bases(split + 0xff8U), 1, 1));
  stays_inline(a32_case("21 crossing leader", {vldr_d(0, 0, 0), vldr_d(1, 0, 8)},
                        with_bases(split + 0xffcU), 1, 1));
  stays_inline(a32_case("21 straddling loads",
                        {ldr(1, 0), ldr(2, 0, 16), ldr(3, 0, 20)},
                        with_bases(split + 0xff8U), 1, 2));
  stays_inline(a32_case("21 straddling stores",
                        {str(1, 0), str(2, 0, 16), str(3, 0, 20)},
                        with_bases(split + 0xff8U), 1, 2));
}

/* 22. A form that ends the unit through a helper ends the plan: the access
 * before it has no follower after it, and the one after it starts afresh. */
void helper_ended() {
  const auto qadd16 = [](unsigned rd, unsigned rn, unsigned rm) {
    return with_cond(0x0620'0f10U | rn << 16 | rd << 12 | rm, always);
  };
  for (const auto base : {data_base + 0x100U, split + 0xff8U}) {
    run(a32_case("22 one access before", {ldr(1, 0), qadd16(2, 3, 4), ldr(5, 0, 4)},
                 with_bases(base), 0, 0));
    run(a32_case("22 two accesses before",
                 {ldr(1, 0), ldr(5, 0, 4), qadd16(2, 3, 4), ldr(6, 0, 8)},
                 with_bases(base), 1, 1));
    run(a32_case("22 two accesses after",
                 {qadd16(2, 3, 4), ldr(1, 0), ldr(5, 0, 4)}, with_bases(base),
                 0, 0));
  }
}

// ---------------------------------------------------------------------------
// Random programs with groups in them.

[[nodiscard]] std::uint32_t base_value(Random &random) {
  struct Region final {
    std::uint32_t base;
    unsigned pages;
  };
  static constexpr Region regions[] = {{data_base, 4},
                                       {split, 2},
                                       {top - guest_page, 2},
                                       {evicting, 1}};
  std::uint32_t value;
  const unsigned kind = random.below(100);
  if (kind < 88) {
    const unsigned pick = random.below(100);
    const auto &region = regions[pick < 50 ? 0 : pick < 80 ? 1 : pick < 95 ? 2 : 3];
    const auto page = random.below(region.pages);
    /* The end of a page that another page follows. */
    const bool at_end = page + 1U < region.pages && random.chance(60);
    value = region.base + page * static_cast<std::uint32_t>(guest_page) +
            (at_end ? static_cast<std::uint32_t>(guest_page) - 1U - random.below(48)
                    : 0x40U + random.below(0xe00U));
  } else if (kind < 93) {
    value = random.chance(50)
                ? data_base + static_cast<std::uint32_t>(data_bytes) - 1U -
                      random.below(64)
                : (random.chance(50) ? data_base - 1U - random.below(64)
                                     : data_base + random.below(64));
  } else if (kind < 95) {
    value = (random.chance(50) ? read_only : write_only) + 0x40U +
            random.below(0xe00U);
  } else if (kind < 98) {
    value = 0xffff'ffffU - random.below(40);
  } else {
    value = unmapped + random.below(0x1000U);
  }
  return random.chance(92) ? value & ~3U : value;
}

[[nodiscard]] unsigned data_register(Random &random) { return 3 + random.below(10); }

[[nodiscard]] int small_offset(Random &random, unsigned bound) {
  const int magnitude =
      random.chance(88)   ? static_cast<int>(random.below(17) * 4)
      : random.chance(60) ? static_cast<int>(random.below(bound / 8U + 1U) & ~3U)
                          : static_cast<int>(random.below(bound));
  return random.chance(15) ? -magnitude : magnitude;
}

[[nodiscard]] std::uint32_t random_instruction(Random &random) {
  static constexpr unsigned bases[] = {0, 0, 0, 1, 1, 2, 13};
  const unsigned rn = bases[random.below(7)];
  const unsigned cond = random.chance(12) ? random.below(14) : always;
  const Mode mode = random.chance(70) ? Mode::offset
                    : random.chance(50) ? Mode::pre
                                        : Mode::post;
  const bool wback = mode != Mode::offset;
  unsigned rt = data_register(random);
  switch (random.below(14)) {
  case 0: case 1: case 2:
    if (wback && rt == rn)
      rt = 3;
    return transfer(random.chance(55), random.chance(30), rt, rn,
                    small_offset(random, 2000), mode, cond);
  case 3:
    if (random.chance(10)) // a load into the base
      return ldr(rn == 13 ? 12 : rn, rn, small_offset(random, 64) & ~3, Mode::offset, cond);
    return halfword(random.below(4), rt, rn, small_offset(random, 200), cond);
  case 4:
    return pair(random.chance(55), 2U * (2U + random.below(4)), rn,
                small_offset(random, 200) & ~3, cond);
  case 5: case 6: {
    std::uint32_t list = 0;
    const unsigned count = 1 + random.below(6);
    for (unsigned i = 0; i < count; ++i)
      list |= 1U << (3 + random.below(10));
    const auto block = static_cast<Block>(random.below(4));
    const bool load = random.chance(50);
    if (rn == 13 && random.chance(60))
      return load ? with_cond(pop(list), cond) : with_cond(push(list), cond);
    return multiple(load, block, rn, list, random.chance(50), cond);
  }
  case 7: case 8:
    return vtransfer(random.chance(55), random.chance(50), random.below(16), rn,
                     small_offset(random, 400) & ~3, cond);
  case 9: {
    const bool load = random.chance(50);
    const unsigned count = 1 + random.below(4);
    if (rn == 13 && !load && random.chance(50))
      return vblock(false, true, true, 13, random.below(12), count, cond);
    return vblock(load, random.chance(30), random.chance(50), rn, random.below(12),
                  count, cond);
  }
  case 10:
    return vstructure(random.chance(60), 2U * random.below(5), 1 + random.below(4),
                      rn, random.chance(20) ? 13U : random.chance(15) ? 2U : 15U);
  case 11:
    return add(rn, rn, random.below(60) & ~3U, cond);
  case 12:
    return random.chance(50) ? vmov_core_s(random.chance(20) ? rn : rt, random.below(32))
                             : mov(random.chance(30) ? rn : rt, random.below(200), cond);
  default:
    return sub(rt, rn, random.below(40), cond);
  }
}

void random_programs(unsigned programs) {
  Random random{0x6275'7273'7421ULL};
  std::size_t grouped = 0, followers_total = 0, retired_total = 0;
  unsigned completed = 0;
  for (unsigned index = 0; index < programs; ++index) {
    Case c;
    char name[48];
    std::snprintf(name, sizeof name, "random program %u", index);
    c.row = strdup(name);
    const unsigned length = 4 + random.below(20);
    for (unsigned i = 0; i < length; ++i)
      c.a32.push_back(random_instruction(random));
    c.setup = with_bases(base_value(random), base_value(random), base_value(random));
    c.setup.r[2] = base_value(random);
    c.setup.nzcv = static_cast<std::uint32_t>(random.next()) & 0xf000'0000U;
    for (unsigned r = 3; r < 13; ++r)
      c.setup.r[r] = static_cast<std::uint32_t>(random.next());
    auto &fixture = world().fixture;
    place(fixture, c);
    std::size_t leaders = 0, followers = 0;
    check_plan(c, leaders, followers);
    grouped += leaders != 0 ? 1U : 0U;
    followers_total += followers;
    const std::uint64_t seed = random.next();
    const auto whole = execute(fixture, c, false, seed);
    const auto stepped = execute(fixture, c, true, seed);
    same(c, seed, whole, stepped);
    completed += whole.reason == ExitReason::system_call ? 1U : 0U;
    if (std::getenv("PROBE_TRACE") != nullptr && whole.reason == ExitReason::memory_fault &&
        index < 40)
      std::printf("p%u retired %zu of %zu: %08x fault %llx %s%s\n", index,
                  whole.retired, c.a32.size(),
                  whole.retired < c.a32.size() ? c.a32[whole.retired] : 0U,
                  static_cast<unsigned long long>(whole.fault_address),
                  whole.fault_write ? "W" : "R", whole.fault_alignment ? " align" : "");
    retired_total += whole.retired;
    std::free(const_cast<char *>(c.row));
  }
  std::printf("random programs: %u, %u completed, %zu grouped, %zu followers, "
              "%zu instructions\n",
              programs, completed, grouped, followers_total, retired_total);
  /* A random section that never grouped would prove nothing. */
  if (grouped < programs / 4U || followers_total < programs / 2U) {
    std::fprintf(stderr, "random programs: %zu of %u grouped, %zu followers\n",
                 grouped, programs, followers_total);
    std::abort();
  }
}

} // namespace

int main(int argc, char **argv) {
  const uml::testing::RuntimeTestRoute runtime_route;
  require(jit_available() == 1);
  const unsigned long rows = argc > 1 ? std::strtoul(argv[1], nullptr, 0) : ~0UL;
  const unsigned programs =
      argc > 2 ? static_cast<unsigned>(std::strtoul(argv[2], nullptr, 0)) : 1500U;
  using Row = void (*)();
  static constexpr Row table[] = {
      exact_fit,          straddle,          leader_crosses, permissions,
      leader_fault_address, stack_guard,     fault_after_writeback,
      address_wrap,       alignment_fault,   alignment_distance, base_kills,
      conditional,        link_selector,     tracked,        exclusives_and_ordered,
      eviction,           outlier,           two_slots,      s_shadows,
      library_exits,      helper_ended};
  for (std::size_t i = 0; i < std::size(table); ++i)
    if ((rows >> i & 1U) != 0U)
      table[i]();
  if ((rows >> 31 & 1U) != 0U)
    random_programs(programs);
  the_world.reset();
  std::puts("arm64-jit-a32-probe-group: ok");
  return 0;
}
