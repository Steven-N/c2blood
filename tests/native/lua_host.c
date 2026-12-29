/* Native reference for the Blood callback in tests/harness/lua.blood.
   Both use modulo 2^64 arithmetic on the tested two's-complement host. */
long long host_apply(long long n) {
    return (long long)((unsigned long long)n * 3u + 7u);
}
