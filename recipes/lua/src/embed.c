/* c2blood's in-memory Lua 5.5 embedding. Compiled to Blood with the core.
 * No lauxlib loaders, standard I/O, host OS, binary chunks, or native modules. */
#include <stdlib.h>
#include "lua.h"

/* The only host extension. A method on the calling Blood machine implements it. */
extern long long host_apply(long long);

static void *resize(void *ud, void *ptr, size_t old, size_t size) {
    (void)ud; (void)old;
    if (size == 0) { free(ptr); return NULL; }
    return realloc(ptr, size);
}

static int raise_error(lua_State *L) {
    lua_settop(L, 1);
    return lua_error(L);
}
static int fail(lua_State *L, const char *why) {
    lua_pushstring(L, why);
    return lua_error(L);
}
static int check(lua_State *L) {
    if (!lua_toboolean(L, 1)) {
        if (lua_gettop(L) < 2) return fail(L, "assertion failed");
        lua_settop(L, 2);
        return lua_error(L);
    }
    return lua_gettop(L);
}
static int typename_of(lua_State *L) {
    if (!lua_gettop(L)) return fail(L, "value expected");
    lua_pushstring(L, lua_typename(L, lua_type(L, 1)));
    return 1;
}
static int transform(lua_State *L) {
    if (!lua_isinteger(L, 1)) return fail(L, "host expects one integer");
    lua_pushinteger(L, host_apply(lua_tointeger(L, 1)));
    return 1;
}
static int pause_task(lua_State *L) {
    lua_settop(L, 1);
    return lua_yield(L, 1);
}
static int protected_call(lua_State *L) {
    if (!lua_gettop(L)) return fail(L, "function expected");
    int n = lua_gettop(L) - 1;
    int status = lua_pcall(L, n, LUA_MULTRET, 0);
    lua_pushboolean(L, status == LUA_OK);
    lua_insert(L, 1);
    return lua_gettop(L);
}
static int same(lua_State *L) {
    if (lua_gettop(L) < 2) return fail(L, "two values expected");
    lua_pushboolean(L, lua_rawequal(L, 1, 2));
    return 1;
}
static int collect(lua_State *L) {
    if (lua_gettop(L)) return fail(L, "collectgarbage takes no arguments");
    lua_gc(L, LUA_GCCOLLECT);
    lua_pushinteger(L, 0);
    return 1;
}
static int setup(lua_State *L) {
    lua_pushglobaltable(L); lua_setglobal(L, "_G");
    lua_pushliteral(L, LUA_VERSION); lua_setglobal(L, "_VERSION");
    lua_register(L, "assert", check);
    lua_register(L, "type", typename_of);
    lua_register(L, "host", transform);
    lua_register(L, "yield", pause_task);
    lua_register(L, "error", raise_error);
    lua_register(L, "pcall", protected_call);
    lua_register(L, "rawequal", same);
    lua_register(L, "collectgarbage", collect);
    return 0;
}

lua_State *embed_open(void) {
    lua_State *L = lua_newstate(resize, NULL, 0x2551u);
    if (!L) return NULL;
    lua_pushcfunction(L, setup);
    if (lua_pcall(L, 0, 0, 0) != LUA_OK) { lua_close(L); return NULL; }
    return L;
}

struct source { const char *s; size_t n; };
static const char *read_text(lua_State *L, void *ud, size_t *n) {
    struct source *src = ud;
    (void)L;
    *n = src->n; src->n = 0;
    return *n ? src->s : NULL;
}
static int load_text(lua_State *L, const char *s, size_t n) {
    struct source src = {s, n};
    return lua_load(L, read_text, &src, "=job", "t");
}

int embed_eval(lua_State *L, const char *s, size_t n) {
    lua_settop(L, 0);
    int rc = load_text(L, s, n);
    return rc == LUA_OK ? lua_pcall(L, 0, 1, 0) : rc;
}

static int spawn(lua_State *L) {
    lua_newthread(L);
    return 1;
}

/* While suspended, the thread is anchored at index 1 on the main stack.
 * The first yielded or returned value (or the error object) sits above it. */
static int drive(lua_State *L, lua_State *co, int args) {
    int count = 0;
    int rc = lua_resume(co, L, args, &count);
    if (rc != LUA_OK && rc != LUA_YIELD) {
        lua_pushvalue(co, -1);
        lua_xmove(co, L, 1);
    } else if (count) {
        lua_pushvalue(co, -count);
        lua_xmove(co, L, 1);
        lua_pop(co, count);
    } else lua_pushnil(L);
    if (rc != LUA_YIELD) {
        lua_closethread(co, L);
        lua_remove(L, 1);
    }
    return rc;
}
int embed_start(lua_State *L, const char *s, size_t n) {
    lua_settop(L, 0);
    lua_pushcfunction(L, spawn);
    int rc = lua_pcall(L, 0, 1, 0);
    if (rc != LUA_OK) return rc;
    lua_State *co = lua_tothread(L, 1);
    rc = load_text(co, s, n);
    if (rc != LUA_OK) {
        lua_xmove(co, L, 1);
        lua_remove(L, 1);
        return rc;
    }
    return drive(L, co, 0);
}
int embed_resume(lua_State *L, lua_Integer input) {
    lua_State *co = lua_tothread(L, 1);
    lua_settop(L, 1);
    lua_pushinteger(co, input);
    return drive(L, co, 1);
}
void embed_cancel(lua_State *L) {
    lua_State *co = lua_tothread(L, 1);
    if (co) lua_closethread(co, L);
    lua_settop(L, 0);
}
int embed_collect(lua_State *L) { return lua_gc(L, LUA_GCCOLLECT); }
int embed_kib(lua_State *L) { return lua_gc(L, LUA_GCCOUNT); }
int embed_tag(lua_State *L) {
    return lua_isinteger(L, -1) ? 9 : lua_type(L, -1);
}
lua_Integer embed_integer(lua_State *L) {
    if (lua_isboolean(L, -1)) return lua_toboolean(L, -1);
    return lua_tointeger(L, -1);
}
lua_Number embed_number(lua_State *L) { return lua_tonumber(L, -1); }
const char *embed_string(lua_State *L, unsigned *len) {
    size_t n = 0;
    const char *s = lua_tolstring(L, -1, &n);
    *len = (unsigned)n;
    return s;
}
