/* Minimal pure in-memory SQLite VFS for capability-free (:memory:) execution. */
#include "sqlite3.h"
#include <string.h>
#include <time.h>

static int mem_close(sqlite3_file *f) { (void)f; return SQLITE_OK; }
static int mem_read(sqlite3_file *f, void *buf, int amt, sqlite3_int64 off) {
    (void)f; (void)off;
    if (amt > 0) memset(buf, 0, (size_t)amt);
    return SQLITE_IOERR_SHORT_READ;
}
static int mem_write(sqlite3_file *f, const void *buf, int amt, sqlite3_int64 off) {
    (void)f; (void)buf; (void)amt; (void)off;
    return SQLITE_IOERR_WRITE;
}
static int mem_truncate(sqlite3_file *f, sqlite3_int64 sz) { (void)f; (void)sz; return SQLITE_OK; }
static int mem_sync(sqlite3_file *f, int flags) { (void)f; (void)flags; return SQLITE_OK; }
static int mem_file_size(sqlite3_file *f, sqlite3_int64 *sz) { (void)f; *sz = 0; return SQLITE_OK; }
static int mem_lock(sqlite3_file *f, int lock) { (void)f; (void)lock; return SQLITE_OK; }
static int mem_unlock(sqlite3_file *f, int lock) { (void)f; (void)lock; return SQLITE_OK; }
static int mem_check_lock(sqlite3_file *f, int *out) { (void)f; *out = 0; return SQLITE_OK; }
static int mem_file_ctrl(sqlite3_file *f, int op, void *arg) { (void)f; (void)op; (void)arg; return SQLITE_NOTFOUND; }
static int mem_sector_size(sqlite3_file *f) { (void)f; return 4096; }
static int mem_dev_chars(sqlite3_file *f) { (void)f; return 0; }

static const sqlite3_io_methods mem_io = {
    1, mem_close, mem_read, mem_write, mem_truncate, mem_sync,
    mem_file_size, mem_lock, mem_unlock, mem_check_lock,
    mem_file_ctrl, mem_sector_size, mem_dev_chars
};

static int vfs_open(sqlite3_vfs *v, const char *name, sqlite3_file *f, int flags, int *out_flags) {
    (void)v; (void)name;
    f->pMethods = &mem_io;
    if (out_flags) *out_flags = flags;
    return SQLITE_OK;
}
static int vfs_delete(sqlite3_vfs *v, const char *name, int sync) { (void)v; (void)name; (void)sync; return SQLITE_OK; }
static int vfs_access(sqlite3_vfs *v, const char *name, int flags, int *out) { (void)v; (void)name; (void)flags; *out = 0; return SQLITE_OK; }
static int vfs_fullpathname(sqlite3_vfs *v, const char *in, int n, char *out) {
    (void)v;
    if (n <= 0) return SQLITE_OK;
    size_t len = strlen(in);
    if ((int)len >= n) len = (size_t)(n - 1);
    memcpy(out, in, len);
    out[len] = 0;
    return SQLITE_OK;
}
static int vfs_randomness(sqlite3_vfs *v, int n, char *out) {
    static unsigned int rng = 0x12345678u;
    (void)v;
    for (int i = 0; i < n; i++) {
        rng = rng * 1664525u + 1013904223u;
        out[i] = (char)(rng >> 24);
    }
    return n;
}
static int vfs_sleep(sqlite3_vfs *v, int us) { (void)v; (void)us; return us; }
static int vfs_current_time(sqlite3_vfs *v, double *out) { (void)v; *out = 2460000.5; return SQLITE_OK; }
static int vfs_get_last_error(sqlite3_vfs *v, int n, char *buf) { (void)v; if (n > 0) buf[0] = 0; return 0; }
static int vfs_current_time_i64(sqlite3_vfs *v, sqlite3_int64 *out) { (void)v; *out = 2460000LL * 86400000LL + 43200000LL; return SQLITE_OK; }

static sqlite3_vfs mem_vfs = {
    2, sizeof(sqlite3_file), 512, 0, "c2mem", 0,
    vfs_open, vfs_delete, vfs_access, vfs_fullpathname,
    0, 0, 0, 0, vfs_randomness, vfs_sleep,
    vfs_current_time, vfs_get_last_error, vfs_current_time_i64
};

int sqlite3_os_init(void) { return sqlite3_vfs_register(&mem_vfs, 1); }
int sqlite3_os_end(void) { return SQLITE_OK; }

#ifdef __wasm__
/* Deterministic UTC civil calendar breakdown for guest localtime() without host clock/TZ caps. */
static struct tm g_tm;
static const int month_yday[12] = { 0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334 };

struct tm *localtime(const time_t *t) {
    long long s = t ? (long long)*t : 0;
    long long z = s >= 0 ? s / 86400 : (s - 86399) / 86400;
    long long rem = s - z * 86400;
    int wday = (int)((z + 4) % 7);
    if (wday < 0) wday += 7;
    long long zz = z + 719468;
    long long era = (zz >= 0 ? zz : zz - 146096) / 146097;
    unsigned doe = (unsigned)(zz - era * 146097);
    unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    long long y = (long long)yoe + era * 400;
    unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    unsigned mp = (5 * doy + 2) / 153;
    unsigned d = doy - (153 * mp + 2) / 5 + 1;
    unsigned m = mp < 10 ? mp + 3 : mp - 9;
    y += (m <= 2);
    int leap = ((y % 4 == 0 && y % 100 != 0) || (y % 400 == 0)) ? 1 : 0;
    g_tm.tm_sec = (int)(rem % 60);
    g_tm.tm_min = (int)((rem / 60) % 60);
    g_tm.tm_hour = (int)(rem / 3600);
    g_tm.tm_mday = (int)d;
    g_tm.tm_mon = (int)(m - 1);
    g_tm.tm_year = (int)(y - 1900);
    g_tm.tm_wday = wday;
    g_tm.tm_yday = month_yday[m - 1] + (int)(d - 1) + (m > 2 ? leap : 0);
    g_tm.tm_isdst = 0;
    return &g_tm;
}
#endif
