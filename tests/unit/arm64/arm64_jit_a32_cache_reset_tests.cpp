// SPDX-License-Identifier: GPL-2.0-or-later
/* A chain of AArch32 blocks that fills the code arena while it runs: the
 * cache is cleared in the middle of the chain and the block that did not fit
 * is translated again where the arena starts, with every shared tail (the slow
 * helper, the refill of the TLB, the write-back of the kept registers) at
 * another place than before. Each block loads across a page, stores to a page
 * that needs a refill and branches on; the last one faults. The chain ends as
 * single-stepping ends, with the same registers, memory and fault, in A32 and
 * in T32. */
#include "jit_test_support.hpp"
#include "runtime_test_route.hpp"

#include "cpu/arm64/aarch32/guest_key.hpp"
#include "cpu/arm64/cpu_state.hpp"
#include "cpu/arm64/jit/jit_executor.hpp"
#include "memory/static_guest_memory.hpp"

#include <array>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <span>
#include <string>
#include <vector>

using namespace uml::emulator::tests;

namespace {

namespace arm64 = ::uml::cpu::arm64;
namespace key = ::uml::cpu::arm64::aarch32;
using ::uml::cpu::EngineEvent;
using ::uml::cpu::JitBackend;
using ::uml::cpu::arm64::JitExecutor;
using ::uml::cpu::arm64::JitExecutorDiagnosticsOptions;

constexpr std::size_t page = DARWIN_UML_GUEST_PAGE_SIZE;
constexpr std::uint32_t base = 0x00f0'0000U;
/* Pages 0 to 3 hold the code; the load crosses the end of page 4, and the
 * stores go to page 6. */
constexpr std::size_t region_pages = 8;
constexpr std::size_t data_page = 4;
constexpr std::uint32_t unmapped = 0x6000'0000U;
constexpr std::size_t blocks = 360;
constexpr std::size_t stride = 0x20;

/* The region, writable and executable, in a generation of its own. */
class Region final {
public:
  explicit Region(unsigned long generation)
      : generation_{generation}, backing_{region_pages},
        mapping_{generation, base, backing_, region_pages} {}
  void put32(std::size_t offset, std::uint32_t word) { backing_.put32(offset, word); }
  void put16(std::size_t offset, std::uint16_t half) {
    backing_.put(offset, std::as_bytes(std::span{&half, 1}));
  }
  void put(std::size_t offset, std::span<const std::byte> bytes) {
    backing_.put(offset, bytes);
  }
  [[nodiscard]] std::vector<std::byte> get(std::size_t offset, std::size_t size) const {
    std::vector<std::byte> bytes(size);
    backing_.get(offset, bytes);
    return bytes;
  }
  [[nodiscard]] unsigned long generation() const noexcept { return generation_; }

private:
  unsigned long generation_;
  JitBacking backing_;
  JitMapping mapping_;
};

/* Block k: a load across the end of page 4, a count, a store to page 6 and a
 * branch to block k + 1; the last block loads from an address nothing maps. */
void write_chain(Region &region, bool thumb) {
  for (std::size_t k = 0; k < blocks; ++k) {
    const std::size_t at = k * stride;
    const bool last = k + 1 == blocks;
    if (!thumb) {
      std::vector<std::uint32_t> words;
      if (last) {
        words = {0xe593'7000U, 0xef00'0000U}; // ldr r7, [r3]; svc
      } else {
        const auto offset =
            static_cast<std::uint32_t>(
                (static_cast<std::ptrdiff_t>(stride) - 12 - 8) / 4) &
            0x00ff'ffffU;
        words = {0xe591'4000U, // ldr r4, [r1]
                 0xe285'5001U, // add r5, r5, #1
                 0xe582'4000U | static_cast<std::uint32_t>(k % 8U) * 4U, // str r4, [r2, #..]
                 0xea00'0000U | offset};                                 // b next
      }
      for (std::size_t i = 0; i < words.size(); ++i)
        region.put32(at + 4 * i, words[i]);
    } else {
      std::vector<std::uint16_t> halves;
      if (last) {
        halves = {0x681f, 0xdf00}; // ldr r7, [r3]; svc
      } else {
        const auto offset =
            static_cast<std::uint16_t>(
                (static_cast<std::ptrdiff_t>(stride) - 6 - 4) / 2) &
            0x7ffU;
        halves = {0x680c, // ldr r4, [r1]
                  0x3501, // adds r5, #1
                  static_cast<std::uint16_t>(
                      0x6014U | static_cast<std::uint32_t>(k % 8U) << 6U), // str r4, [r2, #..]
                  static_cast<std::uint16_t>(0xe000U | offset)};           // b next
      }
      for (std::size_t i = 0; i < halves.size(); ++i)
        region.put16(at + 2 * i, halves[i]);
    }
  }
}

struct Result final {
  EngineEvent event{};
  arm64::CpuState cpu{};
  std::size_t retired{};
  std::uint64_t fault_address{};
  bool fault_alignment{};
  ::uml::memory::Access fault_access{};
  std::vector<std::byte> data;
  std::uint64_t arena_resets{};
  unsigned multiword_dispatches_after_reset{};
};

[[nodiscard]] Result run_chain(Region &region, bool thumb, bool single_step,
                               std::size_t arena_bytes, JitBackend backend) {
  JitExecutor executor{
      arm64::JitExecutorOptions{.jit_backend = backend},
      JitExecutorDiagnosticsOptions{.code_arena_size = arena_bytes}};
  ::uml::memory::StaticGuestMemory memory;
  arm64::CpuState cpu{};
  cpu.a32 = 1;
  cpu.pc = thumb ? key::t32_key(base) : key::a32_key(base);
  cpu.registers[1] = base + (data_page + 1U) * static_cast<std::uint32_t>(page) - 2U;
  cpu.registers[2] = base + (data_page + 2U) * static_cast<std::uint32_t>(page);
  cpu.registers[3] = unmapped;
  for (unsigned r = 6; r < 15; ++r)
    cpu.registers[r] = 0x100U + r;
  cpu.registers[13] = base + (data_page + 2U) * static_cast<std::uint32_t>(page) + 0x800U;
  require(executor.begin_execution(region.generation(), cpu.pc));
  executor.set_single_step(single_step);
  Result result;
  result.event = EngineEvent::continued;
  for (unsigned dispatch = 0;
       dispatch < 100000U && result.event == EngineEvent::continued; ++dispatch) {
    std::size_t executed = 0;
    result.event = executor.run_a32_block(cpu, memory, region.generation(), executed);
    result.retired += executed;
    result.arena_resets = executor.cache_validation_diagnostics().arena_resets;
    if (result.arena_resets != 0 && executed > 1)
      ++result.multiword_dispatches_after_reset;
  }
  result.cpu = cpu;
  result.fault_address = executor.fault_address();
  result.fault_alignment = executor.fault_alignment();
  result.fault_access = executor.fault_access();
  executor.end_execution();
  result.data = region.get(data_page * page, 3U * page);
  return result;
}

[[noreturn]] void fail(bool thumb, const std::string &what) {
  std::fprintf(stderr, "cache_clear_moves_the_tails (%s): %s\n",
               thumb ? "T32" : "A32", what.c_str());
  std::abort();
}

/* The chain runs natively with a small arena that it fills, and
 * single-stepped, from the same memory.
 * The small arena must resume multi-instruction dispatches after recycling. */
void cache_clear_moves_the_tails(unsigned long generation) {
  unsigned long id = generation;
  for (const bool thumb : {false, true}) {
    Region region{id++};
    std::vector<std::byte> memory(3U * page);
    for (std::size_t i = 0; i < memory.size(); ++i)
      memory[i] = std::byte{static_cast<std::uint8_t>(i * 7U + 3U)};
    region.put(data_page * page, memory);
    write_chain(region, thumb);
    // The first run's arena holds a few dozen of these blocks, not three
    // hundred and sixty, so the cache is cleared in the middle of the chain
    // (and again); the second run's has room for them all.
    const auto native = run_chain(region, thumb, false, 4096U, JitBackend::legacy);
    region.put(data_page * page, memory);
    const auto whole = run_chain(region, thumb, false, 0U, JitBackend::legacy);
    region.put(data_page * page, memory);
    const auto control = run_chain(region, thumb, true, 0U, JitBackend::legacy);
    region.put(data_page * page, memory);
    const auto v2 = run_chain(region, thumb, false, 4096U, JitBackend::v2);
    if (v2.arena_resets == 0)
      fail(thumb, "the v2 executor did not report an AArch32 arena reset");
    if (v2.multiword_dispatches_after_reset < blocks / 2U)
      fail(thumb, "the v2 arena did not resume multi-instruction AArch32 dispatches after reset");
    const auto fault_pc = static_cast<std::uint32_t>(base + (blocks - 1U) * stride);
    const auto tagged_fault_pc = thumb ? key::t32_key(fault_pc) : key::a32_key(fault_pc);
    auto expected = memory;
    for (std::size_t slot = 0; slot < 8; ++slot)
      std::memcpy(expected.data() + 2U * page + 4U * slot,
                  memory.data() + page - 2U, 4U);
    for (const auto *run : {&native, &whole, &v2}) {
      if (run->event != EngineEvent::memory_fault ||
          control.event != EngineEvent::memory_fault)
        fail(thumb, "the chain did not end in the fault");
      if (run->fault_address != unmapped ||
          run->fault_address != control.fault_address ||
          run->fault_alignment ||
          run->fault_alignment != control.fault_alignment ||
          run->fault_access != control.fault_access ||
          run->fault_access != ::uml::memory::Access::read)
        fail(thumb, "the fault differs from the control");
      if (run->retired != control.retired || run->retired != 4U * (blocks - 1U))
        fail(thumb, "the instructions retired differ from the control");
      if (run->cpu.registers != control.cpu.registers ||
          run->cpu.pc != control.cpu.pc || run->cpu.pc != tagged_fault_pc ||
          run->cpu.nzcv != control.cpu.nzcv)
        fail(thumb, "the registers differ from the control");
      if (run->cpu.registers[5] != blocks - 1U)
        fail(thumb, "a block of the chain was skipped or run twice");
      if (run->data != expected || run->data != control.data)
        fail(thumb, "the chain did not preserve the expected memory");
    }
  }
}

} // namespace

int main(int argc, char **argv) {
  const char *const only = argc > 1 ? argv[1] : nullptr;
  const uml::testing::RuntimeTestRoute runtime_route;
  require(jit_available() == 1);
  if (only == nullptr || std::strstr("cache_clear_moves_the_tails", only) != nullptr)
    cache_clear_moves_the_tails(0x1a32'0c01);
  std::puts("arm64-jit-a32-cache-reset: ok");
  return 0;
}
