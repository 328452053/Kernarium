// SPDX-License-Identifier: GPL-2.0-or-later

#include "aarch32_corpus_pack.hpp"

#include "cpu/arm64/aarch32/guest_key.hpp"
#include "cpu/arm64/jit/a32/a32_compiler.hpp"
#include "cpu/arm64/jit/jit_arena.hpp"
#include "cpu/arm64/jit/jit_linking.hpp"

#include <array>
#include <cstdio>
#include <initializer_list>
#include <numeric>
#include <tuple>

namespace {

namespace arm64 = uml::cpu::arm64;
namespace aarch32 = arm64::aarch32;
using namespace arm64::jit::a32;
using namespace uml::testing::aarch32_corpus;
using uml::testing::require;

const void *direct_record(void *, std::uint64_t) {
  static const arm64::JitBlockLink record{};
  return &record;
}

const void *indirect_record(void *, std::uint64_t) {
  static const arm64::JitIndirectLink record{};
  return &record;
}

struct Sample {
  EmissionCounts counts;
  std::size_t words;
  std::size_t executable_words;
};

Sample compile(const Request &request, bool kept, bool head, bool traffic) {
  A32Compiler compiler{nullptr, kept ? direct_record : nullptr, false,
                      kept ? indirect_record : nullptr};
  compiler.count_prospective_head(head);
  compiler.count_link_transitions(traffic);
  const auto result = compiler.compile(request);
  return {compiler.counts(), result.translation.words.size(),
          result.translation.executable_words};
}

unsigned reason(const EmissionCounts &counts, SiteReason value) {
  return counts.sites[static_cast<unsigned>(value)];
}

struct Totals final {
  std::size_t cases{};
  std::size_t words{};
  std::size_t raw_mismatches{};
};

Sample compare(const Request &request, bool kept, bool head, Totals &totals) {
  const auto off = compile(request, kept, head, false);
  const auto on = compile(request, kept, head, true);
  require(off.counts.traffic_words == 0, "traffic is off");
  require(on.counts.traffic_words % 3 == 0, "three words per increment");
  require(on.executable_words == off.executable_words + on.counts.traffic_words,
          "executable words differ by exactly the traffic instructions");
  // Total words(on) = total words(off) + traffic words + the literal-pool
  // padding delta. A pool is aligned on its own, so an odd number of traffic
  // words can add or remove one padding word; each side's padding comes from
  // the emitter's own count, never from the totals.
  require(on.words + off.counts.pool_padding_words ==
              off.words + on.counts.pool_padding_words + on.counts.traffic_words,
          "total words account for both traffic and literal-pool padding");
  totals.raw_mismatches += on.words != off.words + on.counts.traffic_words;
  totals.words += off.words;
  ++totals.cases;
  require(off.counts.sites == on.counts.sites, "traffic preserves site counts");
  require(std::accumulate(on.counts.sites.begin(), on.counts.sites.end(), 0U) ==
              on.counts.memory_sites, "each emitted site has one reason");
  return on;
}

Sample fixture(std::initializer_list<std::uint32_t> words, bool kept = true,
               bool head = true, std::uint32_t pc = 0x1000) {
  Totals totals;
  const auto result =
      compare({.key = aarch32::a32_key(pc),
               .bytes = std::as_bytes(std::span{words.begin(), words.size()})},
              kept, head, totals);
  require(result.words > 0, "fixture compiles");
  return result;
}

void eligibility_and_exits() {
  constexpr auto ldr = 0xe591'0000U;
  constexpr auto svc = 0xef00'0000U;
  for (const auto &[kept, head, expected] : std::array{
           std::tuple{false, true, SiteReason::not_kept},
           std::tuple{true, false, SiteReason::no_head},
           std::tuple{true, true, SiteReason::eligible}}) {
    const auto counts = fixture({ldr, svc}, kept, head).counts;
    require(reason(counts, expected) == 1, "site uses first failing reason");
    require(std::accumulate(counts.sites.begin(), counts.sites.end(), 0U) == 1,
            "one site, one reason");
    require(counts.kept_entry == kept, "kept entry follows emitted prologue");
    require(counts.fold_sites == 1 && counts.crossing_tests == 1,
            "word LDR folds and tests for crossing");
    require(counts.all_convert == (expected == SiteReason::eligible) &&
                counts.last_refill_read == counts.all_convert &&
                counts.last_slow == counts.all_convert,
            "tails disappear only when all their users convert");
  }
  const auto exclusive = fixture({0xe1b0'2f9fU, 0xf57f'f01fU, svc}).counts;
  require(reason(exclusive, SiteReason::other_slow) == 1,
          "the fused LDREXD/CLREX uses a separate exclusive slow edge");
  const auto vector = fixture({0xf422'070fU, svc}).counts; // vld1.8 {d0}, [r2]
  require(vector.needs_s == 1 && vector.crossing_paths == 1 &&
              vector.crossing_tests == 1,
          "a crossing path needs its own direct slow edge");
  const auto dirty = fixture({0xeeb7'0b00U, ldr, svc}).counts;
  require(reason(dirty, SiteReason::dirty_vector) == 1, "dirty vector at slow edge");
  // VADD.F64 D1, D0, D0 can hold D1 in a shadow, but the write also
  // dirties its Q slot, which is the earlier exclusion.
  const auto shadow = fixture({0xee30'1b00U, ldr, svc}).counts;
  require(reason(shadow, SiteReason::dirty_vector) == 1,
          "a shadowed D write also marks its vector dirty");
  const auto direct = fixture({0xea00'0000U}).counts; // b pc+8
  require(direct.exits_with_record == 1 && direct.first_fallbacks == 1 &&
              direct.bulk_tail == 1 && direct.traffic_words == 3 &&
              direct.relocation_bucket == 2,
          "direct exit record, first fallback, bulk tail and relocation count");
  const auto indirect = fixture({0xe12f'ff1eU}).counts; // bx lr
  require(indirect.exits_with_record == 1 && indirect.traffic_words == 3,
          "indirect dispatch emits one link increment");
  require(fixture({0xea00'0000U}, false).counts.exits_without_record == 1,
          "a linkless branch has no record");
  require(fixture({0xe320'f000U}, true, true, 0x1002).counts.noncanonical_targets == 1,
          "a branch emitted from a misaligned compile key is noncanonical");
#if UML_JIT_MEASUREMENT
  require(fixture({ldr, svc}).counts.traffic_words == 6 + 3,
          "hot site adds six words and refill adds three");
  require(vector.traffic_words == 6 + 3 + 3, "crossing adds three words");
#else
  require(fixture({ldr, svc}).counts.traffic_words == 0 && vector.traffic_words == 0,
          "the product compiler emits no A32 memory traffic increments");
#endif
}

void pool_padding() {
  constexpr auto nop = 0xd503'201fU;
  arm64::Arm64Emitter odd;
  odd.load_literal_constant(0, 0x1234);
  require(odd.finish().size() == 4 && odd.pool_padding_words() == 1,
          "an odd executable prefix pads the literal pool");
  arm64::Arm64Emitter even;
  even.load_literal_constant(0, 0x1234);
  even.emit(nop);
  require(even.finish().size() == 4 && even.pool_padding_words() == 0,
          "an even executable prefix needs no padding");
  arm64::Arm64Emitter no_pool;
  no_pool.emit(nop);
  require(no_pool.finish().size() == 1 && no_pool.pool_padding_words() == 0,
          "no pool needs no padding");
}

void placement_padding() {
  constexpr std::array<std::uint32_t, 1> words{0xd503'201fU};
  arm64::jit::detail::ExecutableArena arena{16U * 1024U};
  arm64::JitBlockLinkTable links{4};
  arm64::JitBlockLink empty{.guest_pc = 1};
  const auto first = arena.store_block(0x1000, words, {}, {}, links, empty);
  const auto second = arena.store_block(0x1004, words, {}, {}, links, empty);
  require(first && second && first.placement_padding_bytes == 0 &&
              second.placement_padding_bytes == 12,
          "the second block skips from one word to a 16-byte boundary");
}

} // namespace

int main(int argc, char **argv) {
  require(argc == 2, "expected AArch32 corpus path");
  eligibility_and_exits();
  pool_padding();
  placement_padding();
  const auto pack = read_pack(read_file(argv[1]));
  Totals base, linked;
  const auto compile_case = [&](const Request &request) {
    compare(request, false, false, base);
    compare(request, true, true, linked);
  };
  for (const auto &record : pack.records) {
    if ((record.profiles & kProfileBit) == 0)
      continue;
    for (const auto &test : record.cases) {
      const auto pc = kCodeBase + test.origin;
      const bool thumb = (test.flags & kFlagThumb) != 0;
      const Request request{
          .key = thumb ? aarch32::t32_key(pc) : aarch32::a32_key(pc),
          .bytes = std::as_bytes(std::span{test.halves})};
      compile_case(request);
    }
  }
  require(base.cases > 0, "the corpus was compiled");
  std::printf("A32 corpus compile: %zu cases, %zu words\n", base.cases, base.words);
  std::printf("A32 corpus traffic: raw total-word mismatches %zu unlinked, %zu linked\n",
              base.raw_mismatches, linked.raw_mismatches);
  const std::array<std::uint32_t, 1> words{0xea00'0000U};
  const Request request{.key = aarch32::a32_key(0x1000),
                        .bytes = std::as_bytes(std::span{words})};
  const auto off = compile(request, true, true, false);
  const auto on = compile(request, true, true, true);
  std::printf("A32 linked B: total words %zu -> %zu, padding %u -> %u, traffic %u\n",
              off.words, on.words, off.counts.pool_padding_words,
              on.counts.pool_padding_words, on.counts.traffic_words);
  std::puts("A32 emission counts passed");
}
