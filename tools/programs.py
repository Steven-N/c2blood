"""Deterministic differential C programs over a deliberately defined common ABI."""
import random

SEED = 0xC2B100
SALTS = (0, 0xffffffff, 0x258182)
# Every body computes r. x, y and v are uint32 values derived from runtime inputs.
# Only unsigned arithmetic can wrap. A signed conversion is range constrained,
# and the only raw object bytes read are from initialized, padding-free words.
FAMILIES = {
    "promotions": """
        int8_t a=(int8_t)((int)(v%251u)-125);
        uint16_t b=(uint16_t)x; uint8_t c=(uint8_t)y;
        U r=(U)(a*103 + b - 7*c) + (a < c);
    """,
    "narrow_store": """
        uint8_t a=(uint8_t)x; uint16_t b=(uint16_t)y;
        a += (uint8_t)v; b -= (uint16_t)(v>>8); ++a;
        U r=(U)b*256u + a;
    """,
    "signed_division": """
        int a=(int)(v%1000000u)-500000, b=(int)(x%113u)+1;
        if (y&1u) b=-b;
        U r=(U)(a/b + 101*(a%b));
    """,
    "wide_shift": """
        Wide a=((Wide)x<<32) | y;
        a += (Wide)v*10000000031ULL;
        U r=(U)(a>>((v>>3)&63u)) ^ (U)(a<<(y&63u));
    """,
    "mixed_signedness": """
        int a=(int)(v%1001u)-500;
        unsigned short b=(unsigned short)x;
        U r=(a < y ? x : y) + (a < b ? (U)a : b) + (a == (int)b);
    """,
    "object_alias": """
        U word=x;
        unsigned char *p=(unsigned char *)&word;
        p[y&3u]^=(unsigned char)v;
        p[(v+1u)&3u]=(unsigned char)(y + p[(x>>1)&3u]);
        U r=word;
    """,
    "pointer_alias": """
        U slots[4]={x,y,v,1u};
        U *a=&slots[v&3u], *b=&slots[x&3u], **q=&a;
        **q += y; *b ^= v;
        U r=*a + 3u*(*b) + (U)(a-b);
    """,
    "padding": """
        Pair p={(uint8_t)v,x,(int16_t)((int)(y%50001u)-25000)};
        unsigned char *p0=(unsigned char *)&p;
        unsigned char *p1=(unsigned char *)&p.value;
        U r=p.value + (U)p.delta + p.tag + sizeof p + (U)(p1 == p0 + offsetof(Pair,value));
    """,
    "struct_by_value": """
        Pair a={.value=x, .tag=(uint8_t)y, .delta=7};
        Pair b=adjust(a,v), c=adjust(b,y);
        U r=c.value + (U)c.delta + b.tag + a.value;
    """,
    "union_bytes": """
        Storage s={.value=x^v}; uint8_t t[4];
        memcpy(t, &s.value, sizeof t);
        t[y&3u]^=(unsigned char)(x+y);
        memcpy(&s.value,t,4);
        U r=s.value + (U)t[3];
    """,
    "aggregate_init": """
        Box b={.numbers={[1]=v,[0]=y},.pair={.value=x,.tag=(uint8_t)v}};
        Box c=b; c.numbers[y%3u] += b.pair.value;
        U r=c.numbers[0] + c.numbers[1]*3u + c.numbers[2]*7u + b.pair.tag;
    """,
    "bitfields": """
        struct Bits { unsigned a:5; unsigned b:9; signed int c:6; unsigned d:4; };
        struct Bits p={x&31u, y&511u, (int)(v%31u)-15, (v>>9)&15u};
        p.a ^= v&31u; p.b = (p.b + p.d)&511u;
        U r=p.a + 32u*p.b + (U)(p.c*13) + p.d;
    """,
    "array_stride": """
        U a[3][4]={{x,v},{y},{1u,2u,3u,4u}};
        U (*row)[4]=a;
        row[x%3u][y%4u]+=v;
        U r=row[0][1]+row[1][0]+row[2][y&3u]+(U)(&row[2]-row);
    """,
    "memmove": """
        U a[6]={x,y,v,x+y,y+v,x+v};
        if (x&1u) memmove(a,a+1,5*sizeof(U)); else memmove(a+1,a,5*sizeof(U));
        U r=a[0]+a[2]+a[5]+a[v%6u];
    """,
    "short_circuit": """
        U a=x,b=y;
        int ok=((v&1u) && ++a) || ((v&2u) && b++);
        U r=(ok ? a++ : b++); r+=a*3u+b;
    """,
    "fallthrough": """
        U r=v;
        switch ((x+y)&7u) {
        case 0: r+=x;
        case 1: r^=y; break;
        case 2: case 3: r-=y;
        case 4: r*=3u; break;
        default: r+=x*y;
        }
    """,
    "goto": """
        U r=x; U k=(v&15u)+1u;
        again: r+=k;
        if (k==1u) goto done;
        if (k&1u) r^=y;
        --k; goto again;
        done: r+=v;
    """,
    "loop_control": """
        U r=x;
        for (U i=0;i<20;i++) {
            if ((i+y)%5u==0u) continue;
            for (U j=0;j<3;j++) { if ((i+j+v)%7u==0u) break; r+=j*x+i; }
            if ((i+v)%19u==0u) break;
        }
    """,
    "do_switch": """
        U i=0, r=v;
        do {
            ++i;
            switch ((x+i)&3u) {
            case 0: r+=i; continue;
            case 1: r+=y; break;
            default: r-=x;
            }
            r^=i;
        } while (i<9);
    """,
    "indirect": """
        Combine f=operations[v&1u];
        U r=f(x,y)+dispatch(operations[(x>>3)&1u],v,x);
    """,
    "sort_callback": """
        U a[7]={v,x,y,v+x,42u,0u,x-y};
        qsort(a,7,sizeof *a,ascending);
        U r=a[0]+a[2]*7u+a[3]*5u+a[5]+a[6];
    """,
    "relocation": """
        static const U *const anchor=&data[2];
        const U *item=middle + (int)(y%5u)-2;
        U r=anchor[v%6u] + *item + (U)(item-anchor) + combine(x,v);
    """,
    "variadic": """
        U r=add_many(5u,x,y,v,x-y,v+1u);
    """,
    "variadic_promote": """
        int8_t a=(int8_t)((int)(x%201u)-100);
        float f=(float)(y%101u)*0.25f;
        U r=weighted(3u,a,f,(int)(v%61u),1.5,-21,2.0);
    """,
    "recursion": """
        U r=descend(x+y,(v&15u)+1u);
    """,
    "compound_literal": """
        Pair *p=&(Pair){.value=x-y,.tag=(uint8_t)v,.delta=-6};
        U *a=(U[4]){p->value,v,y,x};
        U r=a[(p->tag)&3u]+(U)p->delta;
    """,
    "generic": """
        uint16_t k=(uint16_t)y;
        U r=_Generic(k,unsigned short: x+v,default: y);
        r+=_Generic(k+1,int: k,default: 0);
    """,
    "vla": """
        U n=(x&15u)+1u;
        U a[n];
        for(U i=0;i<n;++i) a[i]=i*7u + y;
        n=1;
        U r=a[v%(sizeof a/sizeof *a)]+(U)sizeof a+n;
    """,
    "nonlocal": """
        volatile U z=x;
        jmp_buf jump;
        if (setjmp(jump)==0) { escape(jump,v,&z); z+=13u; }
        U r=z+y;
    """,
    "heap": """
        U *p=calloc(8u,sizeof(U)); if(!p) return 0;
        p[x&7u]=v; p[y&7u]+=x;
        U r=p[x&7u]+p[y&7u]+p[1]; free(p);
    """,
    "float_exact": """
        float f=(float)((int)(x%4001u)-2000)*0.5f;
        double d=(double)(v%1024u)*0.125+f;
        U r=(U)(int)(d*4.0) + (U)(d<(double)(y%500u));
    """,
    "switch_loop": """
        U r=x, i=0;
        switch(v%3u) {
        case 0: do { r+=y;
        case 1: r^=i;
        case 2: r*=3u;
        } while (++i<4u);
        }
    """
}


def expression(rng, depth, variables):
    """Unsigned expression trees. Shift widths, division and remainder are always defined."""
    if not depth:
        return rng.choice([*variables, f"{rng.getrandbits(32)}u"])
    a = expression(rng, depth-1, variables)
    op = rng.choice(["+", "-", "*", "|", "&", "^", "<<", ">>", "%", "/", "?:"])
    if op in ("<<", ">>"):
        return f"({a} {op} {rng.randrange(32)}u)"
    b = expression(rng, rng.randrange(depth), variables)
    if op == "?:":
        return f"((x & {1 << rng.randrange(32)}u) ? {a} : {b})"
    if op in ("/", "%"):
        b = f"({b} | 1u)"
    return f"({a} {op} {b})"


def program(index):
    rng = random.Random(SEED+index)
    family = list(FAMILIES)[index % len(FAMILIES)]
    # Two variable expression trees around a family-specific control or data operation.
    before = expression(rng, rng.randrange(2, 5), ["x", "y"])
    after = expression(rng, rng.randrange(1, 4), ["x", "y", "r", "v"])
    op = rng.choice(["+", "-", "^"])
    body = (f"    U v={before} + {rng.getrandbits(32)}u;\n" + FAMILIES[family] +
            f"    return r {op} {after};\n")
    args = f"{rng.getrandbits(32)}u ^ salt, {rng.getrandbits(32)}u + salt"
    return family, body, args


def make_units(dest, indices):
    """Keep each function's body independent. Split to bound Clang JSON memory."""
    labels, sources = {}, {}
    entry = ['#include "common.h"']
    calls = []
    for start in range(0, len(indices), 64):
        code = ['#include "common.h"']
        fill = [f'void batch{start}(U *out,U salt) {{']
        entry.append(f'void batch{start}(U *, U);')
        calls.append(f'    batch{start}(out,salt);')
        for j, index in enumerate(indices[start:start+64]):
            family, body, args = program(index)
            function = f"static U case_{index}(U x,U y) {{\n{body}}}"
            code.append(function)
            fill.append(f"    out[{start+j}] = case_{index}({args});")
            labels[index] = family
            sources[index] = body
        path = dest / f"batch{start}.c"
        path.write_text("\n".join([*code, *fill, "}", ""]))
    entry += ["void run_all(U *out, U salt) {", *calls, "}", ""]
    (dest / "entry.c").write_text("\n".join(entry))
    return labels, sources
