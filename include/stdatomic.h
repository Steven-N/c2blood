/* cenv/include/stdatomic.h: minimal freestanding C11 atomics for c2blood single-threaded mode. */
#pragma once
#include <stddef.h>
#include <stdint.h>

typedef enum memory_order {
    memory_order_relaxed = 0,
    memory_order_consume = 1,
    memory_order_acquire = 2,
    memory_order_release = 3,
    memory_order_acq_rel = 4,
    memory_order_seq_cst = 5
} memory_order;

typedef _Atomic(_Bool) atomic_bool;
typedef _Atomic(char) atomic_char;
typedef _Atomic(signed char) atomic_schar;
typedef _Atomic(unsigned char) atomic_uchar;
typedef _Atomic(short) atomic_short;
typedef _Atomic(unsigned short) atomic_ushort;
typedef _Atomic(int) atomic_int;
typedef _Atomic(unsigned int) atomic_uint;
typedef _Atomic(long) atomic_long;
typedef _Atomic(unsigned long) atomic_ulong;
typedef _Atomic(long long) atomic_llong;
typedef _Atomic(unsigned long long) atomic_ullong;
typedef _Atomic(intptr_t) atomic_intptr_t;
typedef _Atomic(uintptr_t) atomic_uintptr_t;
typedef _Atomic(size_t) atomic_size_t;
typedef _Atomic(ptrdiff_t) atomic_ptrdiff_t;

typedef struct atomic_flag { _Atomic unsigned char _v; } atomic_flag;

#define ATOMIC_FLAG_INIT { 0 }
#define ATOMIC_VAR_INIT(v) (v)

#define atomic_init(p, v) __c11_atomic_init((p), (v))
#define atomic_load(p) __c11_atomic_load((p), memory_order_seq_cst)
#define atomic_load_explicit(p, o) __c11_atomic_load((p), (o))
#define atomic_store(p, v) __c11_atomic_store((p), (v), memory_order_seq_cst)
#define atomic_store_explicit(p, v, o) __c11_atomic_store((p), (v), (o))
#define atomic_exchange(p, v) __c11_atomic_exchange((p), (v), memory_order_seq_cst)
#define atomic_exchange_explicit(p, v, o) __c11_atomic_exchange((p), (v), (o))
#define atomic_compare_exchange_strong(p, e, d) __c11_atomic_compare_exchange_strong((p), (e), (d), memory_order_seq_cst, memory_order_seq_cst)
#define atomic_compare_exchange_strong_explicit(p, e, d, s, f) __c11_atomic_compare_exchange_strong((p), (e), (d), (s), (f))
#define atomic_compare_exchange_weak(p, e, d) __c11_atomic_compare_exchange_weak((p), (e), (d), memory_order_seq_cst, memory_order_seq_cst)
#define atomic_compare_exchange_weak_explicit(p, e, d, s, f) __c11_atomic_compare_exchange_weak((p), (e), (d), (s), (f))
#define atomic_fetch_add(p, v) __c11_atomic_fetch_add((p), (v), memory_order_seq_cst)
#define atomic_fetch_add_explicit(p, v, o) __c11_atomic_fetch_add((p), (v), (o))
#define atomic_fetch_sub(p, v) __c11_atomic_fetch_sub((p), (v), memory_order_seq_cst)
#define atomic_fetch_sub_explicit(p, v, o) __c11_atomic_fetch_sub((p), (v), (o))
#define atomic_fetch_or(p, v) __c11_atomic_fetch_or((p), (v), memory_order_seq_cst)
#define atomic_fetch_or_explicit(p, v, o) __c11_atomic_fetch_or((p), (v), (o))
#define atomic_fetch_xor(p, v) __c11_atomic_fetch_xor((p), (v), memory_order_seq_cst)
#define atomic_fetch_xor_explicit(p, v, o) __c11_atomic_fetch_xor((p), (v), (o))
#define atomic_fetch_and(p, v) __c11_atomic_fetch_and((p), (v), memory_order_seq_cst)
#define atomic_fetch_and_explicit(p, v, o) __c11_atomic_fetch_and((p), (v), (o))
#define atomic_thread_fence(o) __c11_atomic_thread_fence((o))
#define atomic_signal_fence(o) __c11_atomic_signal_fence((o))
#define atomic_is_lock_free(p) __c11_atomic_is_lock_free(sizeof(*(p)))
#define atomic_flag_test_and_set(p) ((_Bool)(__c11_atomic_exchange(&(p)->_v, 1, memory_order_seq_cst) != 0))
#define atomic_flag_test_and_set_explicit(p, o) ((_Bool)(__c11_atomic_exchange(&(p)->_v, 1, (o)) != 0))
#define atomic_flag_clear(p) __c11_atomic_store(&(p)->_v, 0, memory_order_seq_cst)
#define atomic_flag_clear_explicit(p, o) __c11_atomic_store(&(p)->_v, 0, (o))
