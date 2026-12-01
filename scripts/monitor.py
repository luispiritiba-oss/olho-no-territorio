"""Marco zero, situação atual e alertas dos territórios tradicionais.

Uso:  python scripts/monitor.py            (a partir da pasta do repositório)

- Territórios acompanhados: CEFIR coletivos de povos e comunidades tradicionais (PCT, SICAR/INEMA),
  terras indígenas (FUNAI) e territórios quilombolas (INCRA) da base do aplicativo.
- Para cada território calcula os mesmos critérios do índice do app (v3): mineração sobre o território,
  energia (parque eólico, usina solar, linha de transmissão e subestação em qualquer fase) dentro ou a até
  5 km, sobreposição com UC de proteção integral e desmatamento recente (MapBiomas, grade de ~1,1 km).
- Na primeira execução grava d/monitor/marco-zero.json. Nas seguintes compara com a execução anterior
  (alertas novos) e com o marco zero (o que mudou desde o início) e grava d/monitor/situacao.json e
  d/monitor/alertas.json (histórico acumulado).
"""
import datetime as dt
import glob
import gzip
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from geo import Shape, bb_ov, bb_pad, dist_km, intersects, pts_in_poly, area_ha, kx, KY  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
D = os.environ.get("OT_D") or os.path.join(ROOT, "d")
OUT = os.environ.get("OT_OUT") or os.path.join(D, "monitor")
AMEACA_KM = 5
PERDA_CONFLITO, PERDA_AMEACA, ANOS = 5, 2, 5

FASE_ST = {
    "REQUERIMENTO DE PESQUISA": "pp", "AUTORIZAÇÃO DE PESQUISA": "pe", "DIREITO DE REQUERER A LAVRA": "px",
    "REQUERIMENTO DE LAVRA": "px", "CONCESSÃO DE LAVRA": "ex", "REQUERIMENTO DE LAVRA GARIMPEIRA": "px",
    "LAVRA GARIMPEIRA": "ex", "REQUERIMENTO DE LICENCIAMENTO": "px", "LICENCIAMENTO": "ex",
    "REQUERIMENTO DE REGISTRO DE EXTRAÇÃO": "px", "REGISTRO DE EXTRAÇÃO": "ex",
    "APTO PARA DISPONIBILIDADE": "di", "DISPONIBILIDADE": "di",
}
NIVEL = ["Sem conflito ou ameaça identificados", "Ameaça territorial", "Conflito provável"]


def hoje():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))).strftime("%Y-%m-%d")


def load_json(p, default=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save_json(p, obj, compact=True):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        if compact:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(obj, f, ensure_ascii=False, indent=1)


LOW = {"de", "da", "do", "das", "dos", "e", "em", "na", "no", "nas", "nos", "a", "o"}


def nome_bonito(n):
    """Mesma regra do app (nomeBonito): minúsculas com iniciais maiúsculas."""
    import re
    n = " ".join(str(n or "").split())
    out = []
    for i, w in enumerate(n.lower().split(" ")):
        out.append(w if i and w in LOW else re.sub(r"(^|[-/(])([a-zà-ü])", lambda m: m.group(1) + m.group(2).upper(), w))
    return " ".join(out)


def seg_curto(s):
    s = (s or "").lower()
    if "fundos e fechos" in s or "fundo e fecho" in s:
        return "Fundo e fecho de pasto"
    if "quilomb" in s:
        return "Comunidade quilombola"
    if "geraiz" in s:
        return "Geraizeiros"
    if "extrativ" in s:
        return "Extrativistas"
    if "terreiro" in s:
        return "Povos de terreiro"
    return "Povo ou comunidade tradicional"


def territorios(B):
    MU = [(m[0], Shape(m[1])) for m in B["mu"]]

    def mun_de(g):
        sh = Shape(g)
        c = sh.V.mean(axis=0)
        for nome, m in MU:
            if m.bb[0] <= c[0] <= m.bb[2] and m.bb[1] <= c[1] <= m.bb[3] and pts_in_poly(np.array([c]), m.rings)[0]:
                return nome
        return ""

    from geo import dec as _dec
    BA = [r for g in B["uf"] for r in _dec(g)]

    def na_bahia(g):  # TI e quilombos de estados vizinhos ficam de fora
        return bool(pts_in_poly(Shape(g).V, BA).any())

    T = []
    for r in B["carc"]:
        if r[0] != "PCT":
            continue
        nome = nome_bonito(r[10] if len(r) > 10 else "") or f"CEFIR coletivo sem nome ({r[3]})"
        T.append(dict(id=r[7], nome=nome, tipo="CEFIR coletivo (PCT)",
                      seg=seg_curto(r[11] if len(r) > 11 else ""), mun=r[3],
                      fam=(r[12] if len(r) > 12 else 0) or 0, g=r[8]))
    for r in B["ti"]:
        if (len(r) > 4 and r[4]) or not na_bahia(r[3]):
            continue
        T.append(dict(id="ti:" + r[0], nome="TI " + r[0], tipo="Terra indígena", seg="Povos indígenas", mun=mun_de(r[3]), fam=0, g=r[3]))
    for r in B["qu"]:
        if (len(r) > 4 and r[4]) or not na_bahia(r[3]):
            continue
        T.append(dict(id="qu:" + r[0], nome=r[0], tipo="Território quilombola (INCRA)", seg="Comunidade quilombola", mun=mun_de(r[3]), fam=0, g=r[3]))
    return T


def carregar_objetos(B):
    fase, subs = B["fase"], B["subs"]
    mins = {}
    for f in glob.glob(os.path.join(D, "t", "*.json")):
        j = load_json(f)
        for m in j["min"]:
            if m[0] in mins:
                continue
            fs = fase[m[1]]
            mins[m[0]] = dict(k=m[0], fase=fs, st=FASE_ST.get(fs, "pe"), subs=subs[m[2]], s=Shape(m[7]))
    en = [dict(k="EOL:" + e[0], nome=e[0], tipo="Parque eólico", fase=e[2], s=Shape(e[3])) for e in B["eolp"]]
    en += [dict(k=("UFV:" if e[1] == "UFV" else "EOL:") + e[0], nome=e[0],
                tipo="Usina solar" if e[1] == "UFV" else "Parque eólico", fase=e[2], s=Shape(e[5], "point")) for e in B["enp"]]
    lt = [dict(k=l[0], nome=l[0], tipo="Linha de transmissão", fase="Existente", s=Shape(l[4], "line")) for l in B["lte"]]
    lt += [dict(k=l[0], nome=l[0], tipo="Linha de transmissão", fase="Planejada", s=Shape(l[4], "line")) for l in B["ltp"]]
    se = [dict(k=s[0], nome=s[0], tipo="Subestação", fase="Planejada" if (len(s) > 5 and s[5]) else "Existente", s=Shape(s[4], "point")) for s in B["see"]]
    ucpi = [dict(k=u[0], nome=u[0], s=Shape(u[6])) for u in B["uc"] if len(u) > 8 and u[8] == "PI"]
    return list(mins.values()), en, lt, se, ucpi


class Desm:
    """Desmatamento (MapBiomas, Perda de Vegetação Nativa) a partir da cópia guardada em d/q (~1,1 km)."""

    def __init__(self):
        self.I = load_json(os.path.join(D, "q", "index.json"))
        self.cache = {}

    def tile(self, k):
        if k not in self.cache:
            p = os.path.join(D, "q", k + ".gz")
            if not self.I or k not in self.I["tiles"] or not os.path.exists(p):
                self.cache[k] = None
            else:
                N = self.I["N"]
                a = np.frombuffer(gzip.open(p).read(), dtype=np.uint8)
                self.cache[k] = a.reshape(-1, N, N)
        return self.cache[k]

    def anos(self):
        return self.I["desm"] if self.I else []

    def ha(self, T):
        """Hectares desmatados por ano (vegetação primária + secundária) dentro do território."""
        if not self.I:
            return None
        N, Q = self.I["N"], self.I.get("Q", 25)
        nf, ys = len(self.I["fogo"]), self.I["desm"]
        ny = len(ys)
        w, s, e, n = T.bb
        lat = (s + n) / 2
        cell_ha = (kx(lat) / N) * (KY / N) * 100
        tot = np.zeros(ny)
        ncell = 0
        for tx in range(int(np.floor(w)), int(np.floor(e)) + 1):
            for ty in range(int(np.floor(s)), int(np.floor(n)) + 1):
                A = self.tile(f"{tx}_{ty}")
                if A is None:
                    continue
                i0, i1 = max(0, int((w - tx) * N)), min(N - 1, int((e - tx) * N))
                j0, j1 = max(0, int((ty + 1 - n) * N)), min(N - 1, int((ty + 1 - s) * N))
                if i1 < i0 or j1 < j0:
                    continue
                I, J = np.meshgrid(np.arange(i0, i1 + 1), np.arange(j0, j1 + 1))
                cx = tx + (I.ravel() + .5) / N
                cy = ty + 1 - (J.ravel() + .5) / N
                m = pts_in_poly(np.column_stack([cx, cy]), T.rings)
                if not m.any():
                    continue
                ii, jj = I.ravel()[m], J.ravel()[m]
                ncell += len(ii)
                for y in range(ny):
                    tot[y] += (A[nf + y, jj, ii].astype(float).sum() + A[nf + ny + y, jj, ii].astype(float).sum()) / Q
        if not ncell:
            return None
        return {str(ys[y]): round(tot[y] * cell_ha, 1) for y in range(ny)}


def avaliar(T, sh, area, mins, en, lt, se, ucpi, desm):
    bb5 = bb_pad(sh.bb, AMEACA_KM)
    C, A, itens = [], [], {}

    def add(chave, lista):
        itens[chave] = sorted(lista, key=lambda x: x["k"])

    mi = [m for m in mins if bb_ov(sh.bb, m["s"].bb) and intersects(sh, m["s"])]
    add("min", [dict(k=m["k"], fase=m["fase"], st=m["st"], subs=m["subs"]) for m in mi])
    ex = [m for m in mi if m["st"] == "ex"]
    ou = [m for m in mi if m["st"] != "ex"]
    if ex:
        C.append(f"Mineração com extração autorizada sobre o território ({len(ex)})")
    if ou:
        A.append(f"Mineração em pesquisa, pedido ou oferta sobre o território ({len(ou)})")

    for chave, arr in (("en", en), ("lt", lt), ("se", se)):
        L = []
        for o in arr:
            if not bb_ov(bb5, o["s"].bb):
                continue
            d = dist_km(sh, o["s"])
            if d <= AMEACA_KM:
                L.append(dict(k=o["k"], nome=o["nome"], tipo=o["tipo"], fase=o["fase"], d=round(d, 2)))
        add(chave, L)
        dentro = [x for x in L if x["d"] == 0]
        perto = [x for x in L if x["d"] > 0]
        rot = {"en": "Energia eólica ou solar", "lt": "Linha de transmissão", "se": "Subestação"}[chave]
        if dentro:
            C.append(f"{rot} {'cruzando o' if chave == 'lt' else 'dentro do'} território ({len(dentro)})")
        if perto:
            A.append(f"{rot} a até {AMEACA_KM} km do território ({len(perto)})")

    uc = [u for u in ucpi if bb_ov(sh.bb, u["s"].bb) and intersects(sh, u["s"])]
    add("uc", [dict(k=u["k"], nome=u["nome"]) for u in uc])
    if uc:
        C.append(f"Sobreposição com unidade de conservação de proteção integral ({len(uc)})")

    perda = None
    serie = desm.ha(sh)
    if serie:
        anos = sorted(serie)[-ANOS:]
        ha5 = sum(serie[a] for a in anos)
        pct = ha5 / area * 100 if area > 0 else 0
        perda = dict(ha=round(ha5, 1), pct=round(pct, 2), de=anos[0], ate=anos[-1], ultimoAno=anos[-1], haUltimoAno=serie[anos[-1]])
        if pct > PERDA_CONFLITO:
            C.append(f"Desmatamento de {pct:.1f}% do território entre {anos[0]} e {anos[-1]} (MapBiomas)".replace(".", ","))
        elif pct >= PERDA_AMEACA:
            A.append(f"Desmatamento de {pct:.1f}% do território entre {anos[0]} e {anos[-1]} (MapBiomas)".replace(".", ","))
    nivel = 2 if C else 1 if A else 0
    return dict(nivel=nivel, conflito=C, ameaca=A, desm=perda, itens=itens)


def classificar(itens, perda):
    """Textos e nível a partir dos itens (usado também para os territórios juntados)."""
    C, A = [], []
    mi = itens.get("min", [])
    ex = [m for m in mi if m["st"] == "ex"]
    if ex:
        C.append(f"Mineração com extração autorizada sobre o território ({len(ex)})")
    if len(mi) - len(ex):
        A.append(f"Mineração em pesquisa, pedido ou oferta sobre o território ({len(mi) - len(ex)})")
    for chave, rot in (("en", "Energia eólica ou solar"), ("lt", "Linha de transmissão"), ("se", "Subestação")):
        L = itens.get(chave, [])
        dentro = [x for x in L if x["d"] == 0]
        if dentro:
            C.append(f"{rot} {'cruzando o' if chave == 'lt' else 'dentro do'} território ({len(dentro)})")
        if len(L) - len(dentro):
            A.append(f"{rot} a até {AMEACA_KM} km do território ({len(L) - len(dentro)})")
    if itens.get("uc"):
        C.append(f"Sobreposição com unidade de conservação de proteção integral ({len(itens['uc'])})")
    if perda:
        txt = f"Desmatamento de {perda['pct']:.1f}% do território entre {perda['de']} e {perda['ate']} (MapBiomas)".replace(".", ",")
        if perda["pct"] > PERDA_CONFLITO:
            C.append(txt)
        elif perda["pct"] >= PERDA_AMEACA:
            A.append(txt)
    return 2 if C else 1 if A else 0, C, A


JUNTAR_MIN = 0.8  # mesmo território quando ao menos 80% de um registro está dentro do outro


def _fracao_dentro(a, b):
    """Parte (0 a 1) da área de a que está dentro de b, por uma grade de 30 x 30 pontos."""
    w, s, e, n = a.bb
    P = np.array([(x, y) for x in np.linspace(w, e, 30) for y in np.linspace(s, n, 30)])
    dentro = pts_in_poly(P, a.rings)
    return 0.0 if not dentro.any() else float(pts_in_poly(P[dentro], b.rings).mean())


def agrupar(T, shapes):
    """Junta registros que são o mesmo território (CEFIR repetido, CEFIR + INCRA, partes de uma TI).
    Ajustes da equipe em d/monitor/grupos-ajustes.json: {"separar": [id, ...], "juntar": [[id, id], ...]}."""
    aj = load_json(os.path.join(OUT, "grupos-ajustes.json"), {}) or {}
    separar = set(aj.get("separar", []))
    ids = [t["id"] for t in T]
    pai = {i: i for i in ids}

    def raiz(x):
        while pai[x] != x:
            pai[x] = pai[pai[x]]
            x = pai[x]
        return x
    pares = {}
    for i, a in enumerate(ids):
        if a in separar:
            continue
        for b in ids[i + 1:]:
            if b in separar or not bb_ov(shapes[a].bb, shapes[b].bb) or not intersects(shapes[a], shapes[b]):
                continue
            f = max(_fracao_dentro(shapes[a], shapes[b]), _fracao_dentro(shapes[b], shapes[a]))
            if f >= JUNTAR_MIN:
                pai[raiz(a)] = raiz(b)
                pares[(a, b)] = round(f, 2)
    for a, b in aj.get("juntar", []):
        if a in pai and b in pai:
            pai[raiz(a)] = raiz(b)
    G = {}
    for i in ids:
        G.setdefault(raiz(i), []).append(i)
    return list(G.values()), pares


def resumo(estado):
    r = {"total": 0, "conflito": 0, "ameaca": 0, "sem": 0, "porTipo": {}, "porCriterio": {}}
    for t in estado.values():
        r["total"] += 1
        k = ["sem", "ameaca", "conflito"][t["nivel"]]
        r[k] += 1
        pt = r["porTipo"].setdefault(t["tipo"], {"total": 0, "conflito": 0, "ameaca": 0, "sem": 0})
        pt["total"] += 1
        pt[k] += 1
        for txt in t["conflito"] + t["ameaca"]:
            crit = txt.split(" (")[0].split(" de ")[0] if txt.startswith("Desmatamento") else txt.split(" (")[0]
            crit = "Desmatamento" if txt.startswith("Desmatamento") else crit
            r["porCriterio"][crit] = r["porCriterio"].get(crit, 0) + 1
    return r


ROT = {"min": "processo minerário", "en": "empreendimento de energia", "lt": "linha de transmissão", "se": "subestação", "uc": "UC de proteção integral"}
NOVO = {"min": "Novo processo minerário", "en": "Novo empreendimento de energia", "lt": "Nova linha de transmissão", "se": "Nova subestação", "uc": "Nova sobreposição com UC de proteção integral"}


def comparar(antes, agora, data):
    """Alertas: o que entrou, o que mudou de fase e mudança de nível."""
    alertas = []
    for tid, t in agora.items():
        a = antes.get(tid)
        if not a:
            alertas.append(dict(data=data, id=tid, nome=t["nome"], tipo="Território novo na base", texto=f"{t['nome']} passou a ser acompanhado ({t['tipo']}).", nivel=t["nivel"], grave=t["nivel"] == 2))
            continue
        for ch, lst in t["itens"].items():
            old = {x["k"]: x for x in a["itens"].get(ch, [])}
            for x in lst:
                o = old.get(x["k"])
                if not o:
                    if ch == "min":
                        txt = f"Novo processo minerário {x['k']} sobre o território: {x['fase'].lower()}" + (f" ({x['subs'].lower()})" if x.get("subs") else "")
                        grave = x["st"] == "ex"
                    elif ch in ("en", "lt", "se"):
                        onde = "dentro do território" if x["d"] == 0 else f"a {str(x['d']).replace('.', ',')} km do território"
                        txt = f"{x['tipo']} {x['nome']} ({x['fase'].lower()}) {onde}"
                        grave = x["d"] == 0
                    else:
                        txt = f"Sobreposição com {x['nome']}"
                        grave = True
                    alertas.append(dict(data=data, id=tid, nome=t["nome"], tipo=NOVO[ch], texto=txt, nivel=t["nivel"], grave=grave))
                elif ch == "min" and o.get("fase") != x.get("fase"):
                    alertas.append(dict(data=data, id=tid, nome=t["nome"], tipo="Mudança de fase na mineração",
                                        texto=f"Processo {x['k']}: {o['fase'].lower()} → {x['fase'].lower()}", nivel=t["nivel"], grave=x["st"] == "ex"))
                elif ch in ("en", "lt", "se") and (o.get("fase") != x.get("fase") or (o["d"] > 0 and x["d"] == 0)):
                    alertas.append(dict(data=data, id=tid, nome=t["nome"], tipo="Mudança em " + ROT[ch],
                                        texto=f"{x['tipo']} {x['nome']}: {o['fase'].lower()} → {x['fase'].lower()}" + (" (agora dentro do território)" if o["d"] > 0 and x["d"] == 0 else ""), nivel=t["nivel"], grave=x["d"] == 0))
        if a.get("desm") and t.get("desm") and t["desm"]["ultimoAno"] != a["desm"]["ultimoAno"] and t["desm"]["haUltimoAno"] > 0:
            alertas.append(dict(data=data, id=tid, nome=t["nome"], tipo="Desmatamento (MapBiomas)",
                                texto=f"{str(t['desm']['haUltimoAno']).replace('.', ',')} ha de vegetação nativa perdidos em {t['desm']['ultimoAno']}", nivel=t["nivel"], grave=t["nivel"] == 2))
        if a["nivel"] != t["nivel"]:
            alertas.append(dict(data=data, id=tid, nome=t["nome"], tipo="Mudança de situação",
                                texto=f"{NIVEL[a['nivel']]} → {NIVEL[t['nivel']]}", nivel=t["nivel"], grave=t["nivel"] > a["nivel"]))
    return alertas


def main():
    data = os.environ.get("OT_DATA") or hoje()
    B = load_json(os.path.join(D, "base.json"))
    fontes = load_json(os.path.join(D, "fontes.json"), {})
    mins, en, lt, se, ucpi = carregar_objetos(B)
    desm = Desm()
    reg, shapes = {}, {}
    TT = territorios(B)
    for i, t in enumerate(TT):
        sh = Shape(t["g"])
        shapes[t["id"]] = sh
        area = area_ha(sh.rings)
        r = avaliar(t, sh, area, mins, en, lt, se, ucpi, desm)
        c = sh.V.mean(axis=0)
        reg[t["id"]] = dict(nome=t["nome"], tipo=t["tipo"], seg=t["seg"], mun=t["mun"], fam=t["fam"],
                            areaHa=round(area, 1), c=[round(float(c[0]), 4), round(float(c[1]), 4)], **r)
        if i % 100 == 0:
            print(f"{i} registros avaliados", flush=True)

    # um território pode estar em mais de um cadastro: junta os registros repetidos
    grupos, pares = agrupar(TT, shapes)

    def prioridade(i):
        t = reg[i]
        tem_nome = not t["nome"].startswith("CEFIR coletivo sem nome")
        return (t["tipo"].startswith("CEFIR") and tem_nome, tem_nome, t["fam"] or 0, t["areaHa"])
    estado, repetidos = {}, []
    for g in grupos:
        g = sorted(g, key=prioridade, reverse=True)
        p = dict(reg[g[0]])
        if len(g) > 1:
            itens = {}
            for i in g:
                for ch, L in reg[i]["itens"].items():
                    dic = {x["k"]: x for x in itens.get(ch, [])}
                    for x in L:
                        if x["k"] not in dic or x.get("d", 0) < dic[x["k"]].get("d", 0):
                            dic[x["k"]] = x
                    itens[ch] = sorted(dic.values(), key=lambda x: x["k"])
            maior = max(g, key=lambda i: reg[i]["areaHa"])
            p["itens"], p["desm"] = itens, reg[maior]["desm"]
            p["nivel"], p["conflito"], p["ameaca"] = classificar(itens, p["desm"])
            p["fam"] = max(reg[i]["fam"] or 0 for i in g)
            p["areaHa"] = reg[maior]["areaHa"]
            p["registros"] = [dict(id=i, nome=reg[i]["nome"], tipo=reg[i]["tipo"], mun=reg[i]["mun"], fam=reg[i]["fam"], areaHa=reg[i]["areaHa"]) for i in g]
            if any(i.startswith("qu:") for i in g) and not g[0].startswith("qu:"):
                p["tambemINCRA"] = [reg[i]["nome"] for i in g if i.startswith("qu:")]
            repetidos.append(dict(id=g[0], nome=p["nome"], mun=p["mun"], registros=p["registros"],
                                  pares=[[a, b, f] for (a, b), f in pares.items() if a in g and b in g]))
        estado[g[0]] = p
    save_json(os.path.join(OUT, "grupos.json"), dict(regra=f"mesmo território quando ao menos {int(JUNTAR_MIN * 100)}% de um registro está dentro do outro",
                                                     registros=len(reg), territorios=len(estado), grupos=repetidos), compact=False)
    print(f"{len(reg)} registros → {len(estado)} territórios ({len(repetidos)} grupos juntados)", flush=True)

    ref = {k: (v.get("dataLeitura") if isinstance(v, dict) else None) for k, v in (fontes.get("bases") or {}).items()}
    mz_p = os.path.join(OUT, "marco-zero.json")
    sit_p = os.path.join(OUT, "situacao.json")
    al_p = os.path.join(OUT, "alertas.json")
    ant_p = os.path.join(OUT, "situacao-anterior.json")
    mz = load_json(mz_p)
    anterior = load_json(sit_p)
    # rodar de novo no mesmo dia compara com o mesmo ponto de partida (não apaga os alertas do dia)
    if anterior and anterior.get("atualizadoEm") == data:
        anterior = load_json(ant_p)
    elif anterior:
        save_json(ant_p, anterior)
    criado_agora = mz is None
    hist = load_json(al_p, {"alertas": []})

    if mz is None:
        mz = dict(criadoEm=data, fontes=ref, resumo=resumo(estado), territorios=estado,
                  nota="Marco zero: situação de cada território na primeira leitura. Não é alterado pelas atualizações; serve de referência para medir o que mudou.")
        save_json(mz_p, mz)
        print("Marco zero criado em", data)
        novos = []
    else:
        base_cmp = anterior["territorios"] if anterior else mz["territorios"]
        novos = comparar(base_cmp, estado, data)
        hist["alertas"] = novos + [a for a in hist["alertas"] if a["data"] != data]

    desde = [] if criado_agora else comparar(mz["territorios"], estado, data)
    por_t = {}
    for a in desde:
        por_t.setdefault(a["id"], []).append(a["texto"])
    for k, t in estado.items():
        t0 = mz["territorios"].get(k)
        t["nivel0"] = t0["nivel"] if t0 else None
        t["desdeMZ"] = por_t.get(k, [])
    res = resumo(estado)
    res0 = mz["resumo"]
    # contorno simplificado da Bahia para o mapa da página
    from geo import dec as _dec
    cont = []
    for g in B["uf"]:
        for r in _dec(g):
            if len(r) > 200:
                passo = max(1, len(r) // 900)
                cont.append([[round(float(x), 3), round(float(y), 3)] for x, y in r[::passo]])
    sit = dict(atualizadoEm=data, contorno=cont, fontes=ref, marcoZero=mz["criadoEm"], resumo=res, resumoMarcoZero=res0,
               mudancasDesdeMarcoZero=dict(territoriosComMudanca=len({a["id"] for a in desde}),
                                           pioraram=sum(1 for k, t in estado.items() if k in mz["territorios"] and t["nivel"] > mz["territorios"][k]["nivel"]),
                                           melhoraram=sum(1 for k, t in estado.items() if k in mz["territorios"] and t["nivel"] < mz["territorios"][k]["nivel"])),
               territorios=estado)
    save_json(sit_p, sit)
    # retrato de cada atualização (para o boletim semestral/anual comparar começo e fim do período)
    h_p = os.path.join(OUT, "historico.json")
    H = load_json(h_p, {"retratos": {}})

    def retrato(est):
        fam = {0: 0, 1: 0, 2: 0}
        for t in est.values():
            fam[t["nivel"]] += t.get("fam") or 0
        r = resumo(est)
        return {"resumo": {k: r[k] for k in ("total", "conflito", "ameaca", "sem")}, "porTipo": r["porTipo"], "porCriterio": r["porCriterio"],
                "famConflito": fam[2], "famAmeaca": fam[1], "n": {k: t["nivel"] for k, t in est.items()}}
    if mz["criadoEm"] not in H["retratos"]:
        H["retratos"][mz["criadoEm"]] = dict(retrato(mz["territorios"]), marcoZero=True)
    if not criado_agora:
        chave = data + "b" if H["retratos"].get(data, {}).get("marcoZero") else data
        H["retratos"][chave] = dict(retrato(estado), data=data)
    save_json(h_p, H)
    hist["atualizadoEm"] = data
    hist["ultimaExecucao"] = dict(data=data, novos=len(novos), graves=sum(1 for a in novos if a["grave"]))
    save_json(al_p, hist, compact=False)
    print(json.dumps(dict(resumo={k: res[k] for k in ("total", "conflito", "ameaca", "sem")}, alertasNovos=len(novos)), ensure_ascii=False))
    # para o GitHub Actions abrir aviso quando houver alerta
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"alertas={len(novos)}\ngraves={sum(1 for a in novos if a['grave'])}\n")


if __name__ == "__main__":
    main()
