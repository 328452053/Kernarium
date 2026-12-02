# arm64 JIT engine

The JIT emits native blocks for A64, A32 and T32 guest code into its executable
arena. It runs on macOS and, in the development configurations, on an iOS
device whose executable memory a debugger prepares
([`docs/architecture.md`](../../../../docs/architecture.md#executable-code)).
The gadget engine includes none of it. Exclusives,
alignment, the SME profile, the AArch32 profile and the semantic slow path's
role are cross-engine contracts in
[`docs/architecture.md`](../../../../docs/architecture.md). This file records
the lowering contracts that are not obvious from the code; the
[gadget engine](../gadgets/README.md) states the rules both engines share.

## Ownership

| Path | Role |
| --- | --- |
| `jit_arena.cpp` | The executable arena. It reaches executable memory only through `cpu/jit_memory/executable_memory.cpp`. |
| `jit_compiler*.cpp` | Lower A64. |
| `jit_compile_arena.hpp` | The storage a compilation's working containers use, one per executor. |
| `a32/` | Lowers A32 and T32 beside the A64 compiler and without changing it. |
| `jit_executor*.cpp`, `jit_linking.*` | The translation cache and the links. |
| `jit_semantic_*.cpp` | The semantic slow path for what the compiler does not lower. |
| `v2/`, `jit_executor_v2.cpp` | The default A64 backend (below). |

The target is `uml_arm64_jit`.

## Cold code

The JIT compiles a block the first time an address space runs it, and no
translation serves another process: the cache is keyed by the address space,
and the guest's ASLR moves every image anyway. Each exec'd process therefore compiles its whole startup path
again, several times what it costs the gadget engine, and the LTP runner
scales its case bounds for it
([testing](../../../../docs/testing.md#ltp)). An Android guest never stops
translating: its processes' working sets together outgrow the cache at any
budget a device can afford, so the arena is emptied every few seconds and the
guest's boot, launches and background work run several times slower than on
gadgets, while a long single-process computation runs faster in CPU time. The
JIT's products are macOS and iOS device builds that a debugger serves, so the
cold path is not optimized beyond one thing: a compilation takes its working
containers from the executor's arena and a block that fits it allocates
nothing from the heap
([history](../../../../docs/optimization-history.md#jit-cold-code-per-process)).

## Cache budget

The cache's whole-process budget is divided by the budget and the executor
count alone, the same on every platform. Each executor's cache takes
min(cap, budget / executors), where the cap is 256 MiB unless a lower one is
configured; a budget beyond the executors' caps is not allocated, and no
translation is shared between executors
([history](../../../../docs/optimization-history.md#jit-cold-code-per-process)).
The compile arena (64 KiB; a v2 executor's is smaller by what its runtime
context has grown past the bytes the budgets were derived with, so the context
is paid from it and no budget moves)
and the link tables are charged to each executor's share, and a link record is
funded for every 400 bytes of code arena, so the accounted budget does not
change and the code arena takes what the link tables leave. Device preparation
wires each executor's executable region (the code arena and its two
companions) for the process's lifetime, so a larger arena is wired memory: at
four vCPUs and a 256 MiB budget the region is 191.63 MiB, while link records
and the other tables are resident only as used. A block's saved guest words,
which validate it exactly after an unrelated code change, are kept at their
length in one arena per executor, 192 bytes for each cache set (384 in the
geometry of the v2 backend, whose units are longer than legacy blocks, and
which trims the links to the indirect branches of its legacy blocks to a
quarter: the records of a set that the trim frees pay for the words, and the
legacy geometry and the region a device is prepared from keep their bytes;
the same geometry funds a direct-link record for every 800 bytes of arena,
because the AArch32 executor's blocks fill the table and each record chains
the blocks that find one, and accounts no more than it did with a quarter of
the legacy records); a
block that finds the arena full runs without them, is retranslated when stale, and runs
its stores one instruction at a time while another vCPU reserves. The
smallest budget one executor accepts is 825,944 bytes
([`jit_cache_geometry.hpp`](jit_cache_geometry.hpp)).

A change to guest code takes out of use the chain links of the translations
whose guest bytes it covers and leaves the others: a link record keeps the
extent of the code its translation was made from, and the address space's
history of code changes names what changed since the executor last looked.
When the history cannot name it (a flush of the whole address space, more
changes than one query takes, a ring that has moved on) every link of the
address space goes, and each block is looked up and validated again before
it chains.

A table of link records, of direct links or of indirect sites, that has no
room for a block's does not recycle the cache of an executor of the v2
backend: a legacy block (AArch32, or an A64 block v2 declines) is stored with
the records that fit, its own first, and runs unlinked where it has none. An
exit whose target has no record leaves for the dispatcher, a block without a
record of its own is entered only by the dispatcher, and an indirect branch
without a site never trains. The missing records are never made later: a
record is an address that generated code holds, and it leaves only with the
whole cache, which a full arena recycles. The legacy backend alone, whose
tables are funded for its blocks, recycles the cache at a full table, and
counts the reset in `link_table_resets`.

In every JIT run of a build that carries the ahead-of-time component, whether
the run selects it or not, the budget also pays for its tables where it funds
them: every executor's binder and entry-loop state and the process's verdict
table (`jit_cache_aot_charge`) come out of the budget before the shares are
derived, so the wired memory does not grow. A budget whose remainder could not
give an executor a cache the JIT can run with is the JIT's alone
([`docs/architecture.md`](../../../../docs/architecture.md#ahead-of-time-code)).

## Top-byte ignore

When the guest ignores the top byte of data addresses (`CpuState::tbi_enabled`,
which the host turns off with `--guest-no-top-byte-ignore`), a translation is
compiled for it and its key says so (`translation_mode_tbi`), so a block runs
only under the setting it was translated for. Every access, whatever register
is its base, then strips bits 63:56 of its final address with one `ubfx` before
the address is translated, and a translation compiled without it holds no check
at all. The TLB, a page fault and the fault address a signal reports therefore
see the untagged address, as the semantic path reports it. Exclusives, atomics
and ordered accesses strip before they translate and record the host address,
so the monitor guards the location and not the pointer.

## Exclusive runs

A block that starts at a load-exclusive runs it with its store-exclusive on the
host's own monitor when the words between are at most four register-only
instructions (move wide, add and subtract, logical, in immediate and register
forms) and conditional branches that leave the run, and the executor's fetch
reaches the store (`jit_exclusive_run.hpp` judges the words, one decoder for
the fetch and for the compiler; the fetch reads on across at most one page
boundary). A pair (LDXP with STXP, eight or sixteen bytes) is one such run over
two registers. Each guest register the run touches has a scratch host copy,
taken before the load and written back after the store, so the host interval
holds nothing but the run's own words; a run may write a register it also
reads, never the base. A branch that leaves discards the attempt: the
load-exclusive re-executes on the software reservation and the guest takes the
branch from there, so no exit clears the monitor and continues. The
tracked-store variant, and v2's tracked unit, fuse the same runs and record
the store's range only after a host store that succeeded; v2's leaves a run
that discards the store-exclusive's status to its words. A run with no exit
that leaves it (no conditional branch, no conditional store) may be linked to,
and the AArch32 compiler links the block that precedes it. One that can leave
is linked to when its rollback can put back the guest registers it overwrote
before its store (at most two, held in scratch hosts from before the load, with
all fifteen published at the exit); otherwise it is entered only from the
executor. A run the decoder or the pool of seven scratch registers cannot take
is a block of one semantic instruction.
`jit_compiler_exclusive_run.cpp` states what fuses.

A CLREX ends its block (and a v2 unit), so the executor ends the vCPU's software
reservation before the words after it run, and a fused run's end clears the monitor's key
with its size. Both clear the evidence of a bound's cut as well, since the pair
that ended there is not the one the cut ended.

A software reservation ends at the first dispatch end that finds it older than
four dispatches or 64 guest instructions (`jit_reservation_life.hpp`): a
dispatch is one return to the executor, the one that ran the load-exclusive
does not count, and a call or a return counts as the instructions it runs; a
v2 unit's words before the exclusive it ends with count as a dispatch of their
own, as when the exclusive was a block of its own. The
bound clears the monitor and ends the registration, and nothing else: a fused
run's side exit still leaves the reservation open, which the recursive lock's
second store-exclusive needs. A store-exclusive that runs after the bound
cleared its reservation fails, and marks the load-exclusive's site in the
vCPU's filter of sites the bound never cuts, which only grows. The cut leaves
the rest of the attempt as it was before the bound: until the guest's next
load-exclusive, store-exclusive or CLREX, or the end of the run, AOT code
stays out of that vCPU (rewritten code charges tens of units per return, so a
long pair would end its slice between the cut and its store-exclusive), and no
other vCPU's stores are tracked. The cut attempt has spent its slice, so a
store-exclusive that marks a site no store-exclusive had marked also ends the
run, as a spent budget does (`JitExecutor::renewal_pending`, once for each of
the filter's 256 bits in a vCPU's life), and the retry starts with a fresh
slice. A pair longer than the bound therefore completes on its second attempt
on a vCPU (a carrier that has not learned the site cuts once more), or at the
first attempt after the slice ends that the code before the bound would also
have met, whatever other tasks, signals or moves intervene; nothing is
remembered across a slice's end. A pair longer than the bound whose own retry
path can never fit a pair into one slice (a failure path that yields and backs
off for most of a slice, or calls that rewritten code charges at tens of units
before the pair) only ever completed at its first try, which the cut now
spends, so it does not complete, and the renewal cannot change that.
A reservation abandoned within its slice never runs a store-exclusive (a CLREX
or another pair in between ends the evidence), so it is cut every time, and
its vCPU runs the engine's blocks until its next exclusive or the end of the
run. Only a reservation the executor opened in the run under way ages;
a monitor a run is handed is left alone.

## Ahead-of-time code

A64 dispatch runs the AOT series of entries
([`docs/architecture.md`](../../../../docs/architecture.md#ahead-of-time-code))
after the single-step and trapped-FP checks and before the block lookup, in
`run_block_body<true>`, which the engine picks once per run when the executor
was made with the component on. The host (`AotHost`) lends the series three
things the JIT owns: the block store publication an entry runs inside (refused
while any vCPU holds a reservation, as a tracked block would be), the TLB, and
`resolve_aot_step`, which runs the JIT's one block at the PC with chaining
stopped (`unlinked_chain_selector`) so the series ends after a step. A32 and
T32 never reach it, and neither does a guest in an SME mode.

## Backends

An executor compiles A64 into the units of `v2/` where it can, which is the
default; `DARWIN_UML_A64_JIT_BACKEND=legacy` is a diagnostics switch that makes
it use the legacy backend alone, and any word but `v2` does the same. The units
of v2 hold the integer and the floating-point and Advanced SIMD
data-processing words (FJCVTZS with the correction of its flags on a host that
needs one, and FCADD and FCMLA, among them), ADR, ADRP, the loads and stores
(SIMD&FP, structure, ordered and atomic accesses and DC ZVA among them), the
exclusive runs above
and the exclusives no run fuses (a load-exclusive or store-exclusive, LDXP,
STXP and, for a guest told of FEAT_LSE, CASP in every size and ordering, each
its unit's last word: the unit leaves for the dispatcher, which runs the word
once the unit's publication has ended; without LSE CASP is illegal at the
word), CLREX (the software monitor's every field cleared, the unit's last
word) and UDF (illegal at the word, nothing retired for it),
CRC32 and CRC32C of every size on a host that has them, the barriers and
the system registers of the thread pointer, the floating-point state and the
flags (NZCV, one host word each way, since a unit's flags are the host's), DC CVAU, CVAC and CIVAC
(no code, as in the legacy backend and the gadget engine: the word names an
address and faults on none), SVC
and BRK (each ends its unit in the exit of its
event: the system call resumes after the SVC, the breakpoint at the BRK, both
retire, and a unit whose entry charge fails runs neither), IC IVAU (it ends its
unit in the terminal exit of a helper (which runs under the host's FP
environment) that publishes the code change of its address and leaves the PC
after it, and an address nothing maps is the note
the entry loop turns into a fault at the word), FEAT_MOPS (the prologue and the
epilogue of CPY, CPYF and SET end their unit in the terminal exit of the legacy
backend's helper, a prologue followed by the main stage and epilogue of its
operation is one call of it, the main stage is no code, and the sequence is
never split by the length of a unit), the host's own reads of the counter registers (CNTFRQ_EL0, CNTVCT_EL0 and,
with FEAT_ECV, CNTVCTSS_EL0), DIT (its register forms and its immediate form
need FEAT_DIT and keep PSTATE.DIT in a byte of the guest's state, the register
holding it in bit 24), MSR DAIFSet and DAIFClr (illegal at the word, retiring
nothing, where the guest's state says EL0 may not use them), the FEAT_FlagM and
FlagM2 words (the host's own, with the flags the host's; AXFLAG and XAFLAG
need both features, as the guest is told of FlagM2 only with FlagM), the
FEAT_CSSC words
(the host's own with the extension; without it, integer sequences that touch
no vector register and leave the flags as they were), every HINT word (a
NOP for a guest with none of the
extensions they belong to, as the legacy backend lowers them), the prefetches
PRFM and PRFUM in the forms it lowers (a NOP too), and the branches. A unit is a superblock of at most 64
instructions: it goes on past a conditional branch, up to the sixth, and ends
after B, BL, BR, BLR, RET, a conditional branch that is always taken, a write
to FPCR (the mode its following words run in), SVC, BRK, IC IVAU, a FEAT_MOPS
prologue or epilogue, an exclusive no run fuses, CLREX and UDF, a word it does
not lower and the end of the fetched words. The taken side of a forward conditional is a
linked exit refunding what the unit did not run; a branch to an earlier
instruction of the unit is a back-edge that charges the passes it repeats and
leaves for the dispatcher at its target when the budget cannot pay, so a
dispatch retires at most 4,096 instructions whatever a unit holds, and the
ahead-of-time step returns at a back-edge's target. The accesses of adjacent
instructions through one base register in one direction share one probe (a
run of at most 4,096 bytes, split at a back-edge's target), and SP's alignment
is tested once on each path through a unit. A run of 33 bytes or more, or any
run through SP that does not lie in one of its 16-byte blocks, whose
probe misses first asks whether its span leaves its page: if it does, its
accesses run again
behind probes of their own, in program order, each with its own stub, and the
unit goes on after the run; a unit with no room for that cold path, in words,
fixups or stubs (a unit holds records for 128 stubs, which the table of every
executor holds at least once), leaves the run's miss to its stub, which hands
the first access to the helper, and is placed all the same. The dispatcher
links a unit's direct exits to the units they lead to, patching only `nop` to
`b` words through the arena's writer, to a unit of the same mode; an indirect
branch (BR, BLR and RET through any register, BLR x30 included, but not XZR)
probes a table of targets keyed by address space and mode, at the entry its
target's bits 13:2 xor-ed with its bits 25:14 select, and a target with a bit
set above 47 (a tag, a non-canonical address) leaves for the dispatcher with
all of it as the PC; a unit that
holds SIMD&FP words tests at its entry that its dispatch set up the guest's
vectors and, where a word reads FPCR or writes FPSR, its FP environment, and
leaves before it ran anything when it did not, so a link or an indirect hit
may enter it from a unit that set up less and the dispatcher enters it again.
A dispatch keeps the guest's vectors loaded for the sixteen after one that held
them, while the guest's image is loaded (the run, a change of vCPU, a recycled
cache and a deferred image end the window), and advertises the FP environment
with them when the guest's pair is installed and the AArch32 engine's Standard
mode (`CpuState::a32_fp_standard`) is not, so a dispatch that begins at a unit
with no SIMD&FP word does not leave the next unit that needs them; a unit
that needs the environment starts the guest's over the Standard mode.
A unit that overflows the builder it is lowered into (its words, fixups or
records of stubs; a word a lowering refuses is no overflow) is lowered again
from the first half of its words, and from the first half of those, down to one
word, at most six times; the words after the prefix are the next units, and a
builder that holds not even one word hands the word to the legacy backend. A change to guest code
retires the units it touches and takes back the links to them; a full table
of units, or of the records of its stubs, or a full arena, recycles the cache
once when the next unit is compiled and the unit is placed again (one still not
placed is the legacy backend's), and a full table of links at the next
dispatch, each before any unit is entered. A
load or store probes the TLB inline; a miss refills and resumes in the unit,
an access that itself crosses a page end or faults takes the legacy terminal
helper. The refill is C++ and
runs under the host's FP environment, so its bridge saves what the unit has
live and no more: the whole vector file when the dispatch's flags say the unit
holds it (with them clear the guest's vectors are in CpuState), and the guest's
FPCR and FPSR only while its environment is live in the host's registers
(`CpuState::gadget_fp_active`, which an ahead-of-time step, a legacy block or a
dispatch that needed no environment leaves live whatever the flags say), when
it installs the host's pair for the call and the guest's after. A terminal exit
leaves the host's pair installed, commits the guest's FPSR to CpuState and ends
the environment before its helper runs. Every dispatch that
may run a store holds the block store publication, so the store is no link
requirement. While a reservation is held a unit with stores runs as its tracked
unit, and one without chains as a legacy block without stores does, holding no
publication: its budget fails the charge of every unit with stores, which
leaves at its entry before it ran anything, and the dispatcher runs that unit
tracked. A tracked unit is the same superblock lowered again from the code in
memory, cached with the unit under the key with bit 60 set
(`translation_mode_tracked`) and retired with it by a change to the code. It
has no link and no back-edge, so every exit, a register exit included, leaves
to the dispatcher, and it does not coalesce its stores: each store writes the
host range it wrote into the context's array of 64 records
(`UML_V2_CTX_STORES`) at its instruction's index, after the access and before
a writeback. The executor zeroes the records before the entry and publishes
them (`invalidate_store_ranges`) when the unit returns, before the reservation
is looked at and before an atomic left to the dispatcher runs. A fused
exclusive run records its store only if the store-exclusive succeeded. When
the compile of the tracked unit is refused, the dispatch runs the legacy
backend's tracked variant of the words. Each
stub of a memory access carries the number of its record, which a unit is
numbered with as it is placed, from the size of the table of records (24 bytes
each, one for each 64 bytes of arena at the most; where a unit resumes after a
refill is a 32-bit offset from the base of the arena, which holds for every
slab of it): the table is emptied with
the arena, a unit placed again after a reset is numbered again, and a number
that no record has (a stub that was never numbered carries the last) takes the
fatal exit. A unit that would pass the table's capacity stays on the backend
above. The linking tables, the context the
units reach through the frame and that table of records, at its capacity, are
charged to the executor's budget, which is the legacy executor's: the code
arena takes what they leave, and one whose budget cannot fund them beside the
smallest code arena runs the legacy backend.
A SIMD&FP word needs the environment unless `v2_fp.cpp` lists its class as
free of it: the moves and permutes of bits, the integer arithmetic, compares,
reductions and shifts that do not saturate, the dot products and matrix
multiplies of 8-bit integers, the polynomial and cryptographic transforms and
the modified immediates, which need the vectors alone. The saturating words set
FPSR.QC, and FABS, FNEG, BFCVT and every word that rounds, compares or converts
as floating point read the FPCR (its AH and NEP bits change what even a
negation leaves), so a class that is not listed, including one that a later
change to the decoder adds, is a user of the environment.
Every other word, a guest in an SME mode, a single step and trapped floating
point run on the legacy backend, which compiles a block from the PC that v2
hands over; so does AArch32.

## Software TLB

Both A64 backends and AArch32 share the executor's one TLB
([`darwin/memory/tlb.hpp`](../../../memory/tlb.hpp)). A miss is filled through
the executor's execution context (`Tlb::execution_context`), which the
executor sets when it makes the context for a generation and clears before it
drops one, as the gadget engine does: the page is resolved in the generation's
own state while the context is entered, not through the calling thread's
address space.

## Streaming mode

The JIT follows the streaming-mode rules that the
[gadget engine](../gadgets/README.md#streaming-mode) states for both engines.
What is the JIT's own:

- Every translation, link and indirect site is keyed by the guest's SVCR mode as
  well as its PC, so a block runs only in the mode it was translated for; mode 0
  translations are unchanged. SM=0 translations run with the host's SME off and
  hold no SVE or SME instruction.
- An SM=1 translation keeps the guest's Z, P, ZA and ZT0 in the identically
  numbered host registers: its external prologue enters streaming mode and
  fills them from the register file, and every epilogue and host helper call
  first leaves streaming mode and spills them. Helpers are terminal, so no SM=1
  code runs after one, and a TLB miss takes a streaming bridge that leaves and
  re-enters around the walker. The transitions preserve NZCV, and SM=1 code
  emits no AdvSIMD instruction of its own.
- A load or store runs as the guest's own word when every byte it can span
  lies in one guest page the TLB holds; a crossing, a TLB miss, a failed
  translation or a misaligned SP base takes a terminal helper that does the
  whole access. SME2, every other SVE and SME word, and AdvSIMD and the
  FEAT_LSFE and FEAT_LSUI loads and stores in streaming mode are the
  illegal-instruction exit.

## AArch32

`A32Compiler` ([`a32_compiler.hpp`](a32/a32_compiler.hpp)) reuses the A64
compiler's register residency, flag machine, cold paths, direct and indirect
links, tracked stores and publication. The comments of `a32/` state each
family's lowering; these contracts span them.

- R0-R14 are resident host registers (`resident_gpr_hosts` in
  `jit_compiler_families.hpp`). A linked translation keeps them there from
  block to block: the registers are loaded before the block's internal entry,
  which only the executor reaches, a link leaves them in their hosts, and every
  return to the executor, a refused link included, writes all fifteen back
  (by one subroutine of the translation, entered with `bl`).
  Link sequences therefore use x10 and x11, and no lowering may use a host
  register of a core register as scratch. An unlinked translation (the
  tracked-store variant, a single instruction) loads at first use and writes
  back at every exit.
- At the start of a block a load-exclusive, up to four register instructions
  (flag-setting forms and ADC, SBC and RSC included), conditional branches
  that leave the run (to code after it or before it, as a compare-and-swap's
  out-of-line failure path is placed), a DMB, and the store-exclusive on the
  same address become one host load-exclusive and store-exclusive, so the
  guest's monitor is the host's. The DMB is no instruction of the host pair (a
  barrier inside it may end the monitor): the store becomes a store-release,
  and the barrier follows it, a full one or a store barrier by the guest's
  option; a doubleword run (LDREXD with STREXD) uses a
  host exclusive pair, and LDREXD followed by CLREX is one atomic host load that
  opens no reservation. The tracked-store variant fuses the same runs in a
  window of scratch hosts (`a32_compiler_exclusive.cpp` says what fuses and
  what it declines).
- Every dispatch holds the block store publication, so a chain runs on from a
  block without stores into one with stores. While a vCPU holds a reservation
  a dispatch that begins at a block with stores runs its tracked-store variant,
  and one that begins at a block without runs a chain that links to no block
  with stores. A load-exclusive or store-exclusive the lowering leaves to the
  semantic library never runs inside the publication, since its helper waits
  for every other vCPU's: the block ends (`deferred_exclusive_instruction`) and
  the executor runs the instruction once the publication has ended.
- What the lowering declines, and an access that cannot translate, leaves the
  block through `uml_arm64_jit_a32_execute`, a terminal helper that runs the
  one instruction in the AArch32 semantic library over the TLB, with the
  library's fault ordering. The translation makes one call of it
  (`uml_arm64_jit_a32_execute_in_block`) for all its slow paths, each passing
  its instruction, key, ITSTATE and retired count. An entry in the middle of an
  IT block and a single step run one instruction in the single-instruction
  arena, with the IT state the exit recorded.
- A translation's other out-of-line code is shared the same way. A TLB refill
  is one tail for reads and one for writes, entered with `bl` with the guest
  address in x1 and the TLB in x14, which returns the host pointer in x0 (zero
  for a fault) and changes no flag. Translations are entered and left through
  `uml_arm64_jit_a32_enter`, `_enter_kept` and `_leave` (`jit_a32_frame.S`),
  except in an SME host mode, which keeps its inline frame.
- VFP and Advanced SIMD keep Q0-Q15 in the A64 compiler's vector residency, and
  the switches between the guest's FPCR and the Standard FPSCR value follow the
  [gadget engine's rule](../gadgets/README.md#aarch32). The executor installs
  the guest's FPCR and FPSR for a block that holds a VFP instruction. An odd D
  register that an unconditional double-precision instruction reads or writes
  lives in a host vector register of the resident bank no Q register holds (a
  D shadow), and its Q register lags behind it until something reads that Q
  register or the translation is left: every path that stores the vector
  registers goes through `flush_vectors`, whose prelude writes the shadows
  into their Q registers, so an exit that bypassed it would lose them.
- The JIT presents the Armv8 extensions where the host has their A64 feature,
  decoding against the same profile as the gadget engine (`a32_decode_profile`),
  so a form of an extension the host lacks is UNDEFINED and never reaches the
  semantic library. It lowers the forms that are the host's own instruction
  (`a32_compiler_armv8.cpp`) and runs the rest in the semantic library.

## Measurement build

`-DUML_JIT_MEASUREMENT=ON` at configure compiles `jit_measurement.{hpp,cpp}`
into the executor a product links: counters of the guest instructions each
path retires (v2 units, legacy blocks, the ahead-of-time series and its
steps), the dispatcher's entries, the series' calls, the entries they made and
those that ran out their budget, the cost of compiling on each backend, how
often each table recycled the cache (and the direct-link records the table held
at each clear, against its capacity), and the links v2 made and refused (by
whether the target is of another mode), the AArch32 executor's dispatches (a
chain of linked blocks is one) with the instructions they retired and what
ended each (a system call, a fault, another guest event, an indirect miss, the
chain budget, any other return), the one-instruction translations it ran, the
atomics it handed back, the calls of the AArch32 helper, the links its chains
took, the guest memory instructions its translations executed inline with the
tag lookups of their hot and cold paths and their TLB refills, and the words of
code its compiles stored (by kind of cold path), the
indirect misses and the (estimated) exits at
a unit's entry test, the dispatches that begin under a held reservation with
what they retired, by whether the unit has stores, the entries of v2's
memory slow path with the reason each one that did not resume left through the
terminal exit, the dispatches a v2 executor hands to the legacy backend and the
compiles that find a word v2 does not lower at a unit's start (by the class of
the word: SVC, BRK, CRC32, IC IVAU, FEAT_MOPS, NZCV, DC CVAU, CVAC and CIVAC,
any other), the probes of the table
of indirect targets (the hits, which the units count themselves, through a
host register and through a frame register; the misses, counted where the unit
left, and of them the trainings; the entries a training replaced, a
retirement cleared and a clearing took; and, from `v2/v2_probe_shadow.hpp`,
the share of the trained misses that a second way, a table of twice the
entries and a table with no capacity would have served), with a reporter that
writes their sum over the process's executors to stderr as one `JITMEAS` line
every ten seconds, at exit and, tagged `snap`, whenever the process receives
SIGINFO (the edges of a measured phase). The reporter's thread watches SIGINFO
on a kqueue and installs no handler, so nothing of the host's or the guest
kernel's handling of any signal changes, and a snapshot is taken in every run
of the process. On macOS the line ends with the instructions and cycles the
host counted for the process and its user and system time (those do not depend
on the load of the machine; the iOS SDKs do not publish them). The sum reads
the executors' counters while they run: a line taken in a run is approximate.
It is the build for a phone measurement and holds no test hook.
`scripts/check-no-aot-diagnostics.py` refuses it in every package that does
not name it (`package-ios-frameworks.sh --jit-measurement`), the Andarium
archive and the XCFrameworks included.

## Build and test

```sh
cmake --workflow --preset check-unit
```

The JIT's tests run on macOS, which also runs the iOS region route on a host
variant of the owner (`arm64-jit-debugger-region`, `arm64-jit-debugger-footprint`,
`arm64-jit-memory-preparation`):
`ctest -R '^arm64-jit-'` (the AArch32 ones
are `arm64-jit-a32-*` and `arm64-jit-executor-paths`). Instruction coverage is
in [`docs/a64-instruction-coverage.md`](../../../../docs/a64-instruction-coverage.md)
and [`docs/a32-instruction-coverage.md`](../../../../docs/a32-instruction-coverage.md);
the suites are in [`docs/testing.md`](../../../../docs/testing.md).
