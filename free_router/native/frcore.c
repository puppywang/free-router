/* free-router native core: A* on the global-routing grid.
 *
 * Exactly mirrors GlobalRouter._astar_py (same costs, same neighbour order, same heap ordering on (f, g, node)),
 * so the native and pure-Python routers produce identical routes. Loaded with ctypes; build with
 * `python -m free_router.native.build`.
 *
 * Grid: L layers x ny rows x nx columns, node = (l * ny + iy) * nx + ix.
 * Edges: H (l, iy, ix)->(l, iy, ix+1) index (l * ny + iy) * (nx - 1) + ix
 *        V (l, iy, ix)->(l, iy+1, ix) index (l * (ny - 1) + iy) * nx + ix
 *        C via in cell iy * nx + ix (between adjacent layers)
 */
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define API __declspec(dllexport)
#else
#define API __attribute__((visibility("default")))
#endif

typedef struct { double f, g; int n; } HE;

typedef struct {
    int N;
    double *best;
    int *parent;
    unsigned int *stamp;
    unsigned int cur;
    HE *heap;
    int hn, hcap;
} Ctx;

API void *fr_ctx_new(int N) {
    Ctx *c = (Ctx *)calloc(1, sizeof(Ctx));
    if (!c) return NULL;
    c->N = N;
    c->best = (double *)malloc(sizeof(double) * (size_t)N);
    c->parent = (int *)malloc(sizeof(int) * (size_t)N);
    c->stamp = (unsigned int *)calloc((size_t)N, sizeof(unsigned int));
    c->hcap = 1024;
    c->heap = (HE *)malloc(sizeof(HE) * (size_t)c->hcap);
    if (!c->best || !c->parent || !c->stamp || !c->heap) {
        free(c->best); free(c->parent); free(c->stamp); free(c->heap); free(c);
        return NULL;
    }
    return c;
}

API void fr_ctx_free(void *p) {
    Ctx *c = (Ctx *)p;
    if (!c) return;
    free(c->best); free(c->parent); free(c->stamp); free(c->heap); free(c);
}

static int he_less(const HE *a, const HE *b) {
    if (a->f != b->f) return a->f < b->f;
    if (a->g != b->g) return a->g < b->g;
    return a->n < b->n;
}

static int push(Ctx *c, double f, double g, int n) {
    if (c->hn == c->hcap) {
        int nc = c->hcap * 2;
        HE *h = (HE *)realloc(c->heap, sizeof(HE) * (size_t)nc);
        if (!h) return -1;
        c->heap = h;
        c->hcap = nc;
    }
    int i = c->hn++;
    HE e = {f, g, n};
    while (i > 0) {
        int p = (i - 1) >> 1;
        if (!he_less(&e, &c->heap[p])) break;
        c->heap[i] = c->heap[p];
        i = p;
    }
    c->heap[i] = e;
    return 0;
}

static HE pop(Ctx *c) {
    HE top = c->heap[0];
    HE last = c->heap[--c->hn];
    int i = 0, n = c->hn;
    for (;;) {
        int l = 2 * i + 1, r = l + 1, m = i;
        const HE *best = &last;
        if (l < n && he_less(&c->heap[l], best)) { m = l; best = &c->heap[l]; }
        if (r < n && he_less(&c->heap[r], best)) { m = r; }
        if (m == i) break;
        c->heap[i] = c->heap[m];
        i = m;
    }
    if (n) c->heap[i] = last;
    return top;
}

static inline double getbest(Ctx *c, int n) { return c->stamp[n] == c->cur ? c->best[n] : 1e18; }
static inline void setbest(Ctx *c, int n, double v, int par) { c->stamp[n] = c->cur; c->best[n] = v; c->parent[n] = par; }
static inline int iabs(int v) { return v < 0 ? -v : v; }

/* Returns the number of nodes written to path_out (target first, source last), -1 if unreachable,
 * -2 if path_cap is too small, -3 on allocation failure. */
API int fr_astar(void *ctx, int L, int ny, int nx,
                 const double *capH, const double *capV, const double *capC,
                 const double *occH, const double *occV, const double *occC,
                 const double *hH, const double *hV, const double *hC,
                 const double *lcH, const double *lcV, double via_cost, double pres, double w,
                 const int *sources, int ns, const unsigned char *target, int gx, int gy,
                 int x0, int y0, int x1, int y1, int *path_out, int path_cap) {
    Ctx *c = (Ctx *)ctx;
    int nynx = nx * ny, nH1 = nx - 1;
    c->hn = 0;
    if (++c->cur == 0) { memset(c->stamp, 0, sizeof(unsigned int) * (size_t)c->N); c->cur = 1; }
    for (int k = 0; k < ns; k++) {
        int s = sources[k];
        setbest(c, s, 0.0, -1);
        int r = s % nynx, iy = r / nx, ix = r % nx;
        if (push(c, (double)(iabs(ix - gx) + iabs(iy - gy)), 0.0, s)) return -3;
    }
    while (c->hn) {
        HE t = pop(c);
        double f = t.f, gc = t.g;
        int n = t.n;
        if (gc > getbest(c, n) + 1e-9) continue;
        if (target[n]) {
            int len = 0, m = n;
            while (m != -1) {
                if (len >= path_cap) return -2;
                path_out[len++] = m;
                m = c->parent[m];
            }
            return len;
        }
        int l = n / nynx, r = n % nynx, iy = r / nx, ix = r % nx;
        double lh = lcH[l], lv = lcV[l];
        int e, m;
        double cap, over, cost, ng;
        if (ix < x1) {
            e = (l * ny + iy) * nH1 + ix; cap = capH[e];
            if (cap > 0) {
                over = occH[e] + w - cap;
                cost = (lh + hH[e]) * (over > 0 ? 1.0 + pres * over : 1.0);
                m = n + 1; ng = gc + cost;
                if (ng < getbest(c, m)) { setbest(c, m, ng, n); if (push(c, ng + (double)(iabs(ix + 1 - gx) + iabs(iy - gy)), ng, m)) return -3; }
            }
        }
        if (ix > x0) {
            e = (l * ny + iy) * nH1 + ix - 1; cap = capH[e];
            if (cap > 0) {
                over = occH[e] + w - cap;
                cost = (lh + hH[e]) * (over > 0 ? 1.0 + pres * over : 1.0);
                m = n - 1; ng = gc + cost;
                if (ng < getbest(c, m)) { setbest(c, m, ng, n); if (push(c, ng + (double)(iabs(ix - 1 - gx) + iabs(iy - gy)), ng, m)) return -3; }
            }
        }
        if (iy < y1) {
            e = (l * (ny - 1) + iy) * nx + ix; cap = capV[e];
            if (cap > 0) {
                over = occV[e] + w - cap;
                cost = (lv + hV[e]) * (over > 0 ? 1.0 + pres * over : 1.0);
                m = n + nx; ng = gc + cost;
                if (ng < getbest(c, m)) { setbest(c, m, ng, n); if (push(c, ng + (double)(iabs(ix - gx) + iabs(iy + 1 - gy)), ng, m)) return -3; }
            }
        }
        if (iy > y0) {
            e = (l * (ny - 1) + iy - 1) * nx + ix; cap = capV[e];
            if (cap > 0) {
                over = occV[e] + w - cap;
                cost = (lv + hV[e]) * (over > 0 ? 1.0 + pres * over : 1.0);
                m = n - nx; ng = gc + cost;
                if (ng < getbest(c, m)) { setbest(c, m, ng, n); if (push(c, ng + (double)(iabs(ix - gx) + iabs(iy - 1 - gy)), ng, m)) return -3; }
            }
        }
        if (L > 1) {
            cap = capC[r];
            if (cap > 0) {
                over = occC[r] + 1 - cap;
                cost = (via_cost + hC[r]) * (over > 0 ? 1.0 + pres * over : 1.0);
                double hh = f - gc;
                if (l + 1 < L) {
                    m = n + nynx; ng = gc + cost;
                    if (ng < getbest(c, m)) { setbest(c, m, ng, n); if (push(c, ng + hh, ng, m)) return -3; }
                }
                if (l > 0) {
                    m = n - nynx; ng = gc + cost;
                    if (ng < getbest(c, m)) { setbest(c, m, ng, n); if (push(c, ng + hh, ng, m)) return -3; }
                }
            }
        }
    }
    return -1;
}

API int fr_version(void) { return 1; }
