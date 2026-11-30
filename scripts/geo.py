"""Geometria simples (sem dependências além do numpy) no mesmo formato compacto do aplicativo.

As geometrias do app são texto: "x0,y0,dx1,dy1,..." (inteiros em 1/10.000 de grau a partir de X0,Y0),
com partes separadas por "|". As distâncias são calculadas em km numa projeção local
(equiretangular), igual ao app (KX = 111,32·cos(lat), KY = 110,57).
"""
import math
import numpy as np

X0, Y0 = -47, -19
KY = 110.57


def kx(lat):
    return 111.32 * math.cos(lat * math.pi / 180)


def dec(s):
    out = []
    for part in s.split("|"):
        v = np.array(part.split(","), dtype=np.int64)
        xy = np.cumsum(v.reshape(-1, 2), axis=0)
        out.append(np.column_stack([X0 + xy[:, 0] / 1e4, Y0 + xy[:, 1] / 1e4]))
    return out


def enc(rings):
    parts = []
    for r in rings:
        q = np.round((np.asarray(r) - [X0, Y0]) * 1e4).astype(np.int64)
        keep = np.ones(len(q), bool)
        keep[1:] = np.any(q[1:] != q[:-1], axis=1)
        q = q[keep]
        d = np.vstack([q[:1], np.diff(q, axis=0)])
        parts.append(",".join(str(int(v)) for v in d.ravel()))
    return "|".join(parts)


def bbox(rings):
    a = np.vstack(rings)
    return (a[:, 0].min(), a[:, 1].min(), a[:, 0].max(), a[:, 1].max())


def bb_pad(b, km):
    lat = (b[1] + b[3]) / 2
    dx, dy = km / kx(lat), km / KY
    return (b[0] - dx, b[1] - dy, b[2] + dx, b[3] + dy)


def bb_ov(a, b):
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def area_ha(rings):
    lat = (bbox(rings)[1] + bbox(rings)[3]) / 2
    k = kx(lat)
    tot = 0.0
    for r in rings:
        x, y = r[:, 0] * k, r[:, 1] * KY
        tot += 0.5 * (np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))
    return abs(tot) * 100  # km² -> ha (aproximado; furos tratados por soma com sinal)


def segs(rings, closed=True):
    S = []
    for r in rings:
        if len(r) < 2:
            continue
        a = r[:-1]
        b = r[1:]
        if closed and not np.allclose(r[0], r[-1]):
            a = np.vstack([a, r[-1:]])
            b = np.vstack([b, r[:1]])
        S.append(np.hstack([a, b]))
    return np.vstack(S) if S else np.zeros((0, 4))


def pts_in_poly(P, rings):
    """Pontos (n,2) dentro do polígono (regra par-ímpar, como no app)."""
    P = np.asarray(P)
    inside = np.zeros(len(P), bool)
    for r in rings:
        xi, yi = r[:, 0], r[:, 1]
        xj, yj = np.roll(xi, 1), np.roll(yi, 1)
        for k in range(0, len(P), 2000):
            x = P[k:k + 2000, 0:1]
            y = P[k:k + 2000, 1:2]
            cond = (yi > y) != (yj > y)
            with np.errstate(divide="ignore", invalid="ignore"):
                xc = (xj - xi) * (y - yi) / (yj - yi) + xi
            c = np.logical_and(cond, x < xc)
            inside[k:k + 2000] ^= (np.sum(c, axis=1) % 2 == 1)
    return inside


def _proj(arr, k):
    a = np.array(arr, dtype=float)
    a[..., 0::2] *= k
    a[..., 1::2] *= KY
    return a


def segs_cross(SA, SB):
    """Algum segmento de SA cruza algum de SB?"""
    if not len(SA) or not len(SB):
        return False
    for i in range(0, len(SA), 400):
        A = SA[i:i + 400, None, :]
        B = SB[None, :, :]
        ax, ay, bx, by = A[..., 0], A[..., 1], A[..., 2], A[..., 3]
        cx, cy, dx, dy = B[..., 0], B[..., 1], B[..., 2], B[..., 3]

        def orient(px, py, qx, qy, rx, ry):
            return (qx - px) * (ry - py) - (qy - py) * (rx - px)

        o1 = orient(ax, ay, bx, by, cx, cy)
        o2 = orient(ax, ay, bx, by, dx, dy)
        o3 = orient(cx, cy, dx, dy, ax, ay)
        o4 = orient(cx, cy, dx, dy, bx, by)
        if np.any((o1 * o2 <= 0) & (o3 * o4 <= 0) & ~((o1 == 0) & (o2 == 0))):
            return True
    return False


def pts_seg_dist(P, S, k):
    """Menor distância (km) de cada ponto P a qualquer segmento S."""
    if not len(P) or not len(S):
        return np.full(len(P), np.inf)
    Pk = _proj(P, k)
    Sk = _proj(S, k)
    best = np.full(len(Pk), np.inf)
    for i in range(0, len(Pk), 500):
        p = Pk[i:i + 500, None, :]
        ax, ay, bx, by = Sk[None, :, 0], Sk[None, :, 1], Sk[None, :, 2], Sk[None, :, 3]
        ux, uy = bx - ax, by - ay
        L = ux * ux + uy * uy
        with np.errstate(divide="ignore", invalid="ignore"):
            t = np.where(L > 0, ((p[..., 0] - ax) * ux + (p[..., 1] - ay) * uy) / L, 0)
        t = np.clip(t, 0, 1)
        dxv = p[..., 0] - (ax + t * ux)
        dyv = p[..., 1] - (ay + t * uy)
        best[i:i + 500] = np.sqrt(dxv * dxv + dyv * dyv).min(axis=1)
    return best


class Shape:
    """Geometria preparada: anéis, caixa, segmentos e vértices."""

    def __init__(self, g, kind="poly"):
        self.rings = dec(g) if isinstance(g, str) else g
        self.kind = kind  # poly | line | point
        self.bb = bbox(self.rings)
        self.V = np.vstack(self.rings)
        self.S = segs(self.rings, closed=(kind == "poly")) if kind != "point" else np.zeros((0, 4))


def dist_km(T, O):
    """Distância (km) entre o território T (polígono) e o objeto O; 0 = toca ou está dentro."""
    lat = (T.bb[1] + T.bb[3]) / 2
    k = kx(lat)
    if O.kind == "point":
        if pts_in_poly(O.V, T.rings).any():
            return 0.0
        return float(pts_seg_dist(O.V, T.S, k).min())
    if pts_in_poly(O.V, T.rings).any():
        return 0.0
    if O.kind == "poly" and pts_in_poly(T.V[:1], O.rings).any():
        return 0.0
    if bb_ov(T.bb, O.bb) and segs_cross(T.S, O.S):
        return 0.0
    d1 = pts_seg_dist(O.V, T.S, k).min()
    d2 = pts_seg_dist(T.V, O.S, k).min() if len(O.S) else np.inf
    return float(min(d1, d2))


def intersects(T, O):
    if not bb_ov(T.bb, O.bb):
        return False
    return dist_km(T, O) == 0.0
