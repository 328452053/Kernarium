/* SPDX-License-Identifier: GPL-2.0-or-later */
/* RDTSCP reads the same TSC as RDTSC and the same TSC_AUX as RDPID.
 * Recheck RDPID on both sides and retry if the native thread migrated.
 * R8: both timestamps bracketed. R9: matching AUX, including its high half.
 */
/* CONFIG
{"RegData": {"R8": "1", "R9": "1"}}
*/
	.text
	.globl _start
_start:
	movl $32, %r15d
retry:
	rdpid %r12
	lfence
	rdtsc
	lfence
	shlq $32, %rdx
	orq %rdx, %rax
	movq %rax, %r10
	movabsq $0xabcdef1200000000, %rcx
	rdtscp
	lfence
	movq %rcx, %r13
	shlq $32, %rdx
	orq %rdx, %rax
	movq %rax, %r11
	rdtsc
	lfence
	shlq $32, %rdx
	orq %rdx, %rax
	rdpid %r14
	cmpq %r12, %r14
	je compare
	decl %r15d
	jnz retry
	hlt
compare:
	cmpq %r10, %r11
	setae %r8b
	cmpq %r11, %rax
	setae %al
	andb %al, %r8b
	cmpq %r12, %r13
	sete %r9b
	hlt
