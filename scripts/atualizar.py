"""Atualização automática das bases do Olho no Território.

Uso:
  python scripts/atualizar.py mensal   # mineração (ANM), CEFIR coletivo (SICAR + INEMA) e verificação da EPE
  python scripts/atualizar.py anual    # verifica se o MapBiomas publicou um ano/coleção nova
  python scripts/atualizar.py tudo

Cada fonte é independente: se uma falhar (servidor fora do ar, bloqueio, resposta estranha), os dados
dela continuam como estavam e d/fontes.json registra a falha — o app continua mostrando a data da última
leitura que deu certo. Antes de gravar, cada base passa por uma conferência (número de itens não pode
variar mais que 15% de uma vez; sem isso a gravação é cancelada e fica o aviso para conferir à mão).

Pode rodar no GitHub (todo dia 1º, ver .github/workflows/atualizar-dados.yml) ou num computador com
Python 3 e numpy, dentro da pasta do repositório.
"""
import datetime as dt
import glob
import hashlib
import json
import math
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from geo import Shape, dec, enc, pts_in_poly  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
D = os.path.join(ROOT, "d")
BA_ENV = (-46.7, -18.4, -37.3, -8.5)
VARIACAO_MAX = 0.15
UA = {"User-Agent": "OlhoNoTerritorio/1.0 (+https://luispiritiba-oss.github.io/olho-no-territorio/)"}

ANM = "https://geo.anm.gov.br/arcgis/rest/services/SIGMINE/dados_anm/MapServer/0"
SICAR = "https://geoserver.car.gov.br/geoserver/sicar/wfs"
INEMA = "http://geoserver.inema.ba.gov.br/geoserver/wfs"
EPE_SERVICOS = [
    "https://gisepeprd2.epe.gov.br/arcgis/rest/services/SMA/Webmap_EPE_Sistema_Eletrico_Existente/MapServer",
    "https://gisepeprd2.epe.gov.br/arcgis/rest/services/SMA/Webmap_EPE_Sistema_Eletrico_Planejado/MapServer",
    "https://gisepeprd2.epe.gov.br/arcgis/rest/services/Hosted/SIGA_Eolica_Solar/FeatureServer",
    "https://gisepeprd2.epe.gov.br/arcgis/rest/services/Hosted/Polig_parque2025/FeatureServer",
]
MB_API = "https://prd.plataforma.mapbiomas.org/api/v1"


def hoje():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))).strftime("%Y-%m-%d")


_EXTRA_CA = {}


def _ctx(host=None):
    """Conexão https com conferência do certificado sempre ligada. Aceita a configuração antiga de
    alguns servidores do governo (cifras e renegociação legadas) e, quando o servidor não manda o
    certificado intermediário, acrescenta esse intermediário (baixado do endereço que o próprio
    certificado indica); a cadeia ainda precisa terminar numa autoridade confiável."""
    try:
        import certifi
        c = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        c = ssl.create_default_context()
    try:
        c.set_ciphers("DEFAULT:@SECLEVEL=1")
    except ssl.SSLError:
        pass
    c.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
    for pem in _EXTRA_CA.get(host, []):
        c.load_verify_locations(cadata=pem)
    return c


def _completar_cadeia(host):
    """Lê o endereço do certificado intermediário (campo AIA 'CA Issuers') e o baixa."""
    from cryptography import x509
    from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID
    from cryptography.hazmat.primitives.serialization import Encoding
    pems, cert = [], x509.load_pem_x509_certificate(ssl.get_server_certificate((host, 443)).encode())
    for _ in range(3):
        try:
            aia = cert.extensions.get_extension_for_oid(ExtensionOID.AUTHORITY_INFORMATION_ACCESS).value
        except x509.ExtensionNotFound:
            break
        urls = [a.access_location.value for a in aia if a.access_method == AuthorityInformationAccessOID.CA_ISSUERS]
        if not urls:
            break
        raw = urllib.request.urlopen(urllib.request.Request(urls[0], headers=UA), timeout=60).read()
        cert = None
        for carregar in (x509.load_der_x509_certificate, x509.load_pem_x509_certificate):
            try:
                cert = carregar(raw)
                break
            except ValueError:
                pass
        if cert is None:  # pacote PKCS#7 (.p7b/.p7c), comum em autoridades brasileiras
            from cryptography.hazmat.primitives.serialization import pkcs7
            try:
                lst = pkcs7.load_der_pkcs7_certificates(raw)
            except ValueError:
                lst = pkcs7.load_pem_pkcs7_certificates(raw)
            pems += [c.public_bytes(Encoding.PEM).decode() for c in lst]
            break
        pems.append(cert.public_bytes(Encoding.PEM).decode())
        if cert.issuer == cert.subject:
            break
    _EXTRA_CA[host] = pems


def _abrir(url, h, timeout):
    host = url.split("/")[2]
    try:
        return urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout, context=_ctx(host))
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY_FAILED" not in str(e) or host in _EXTRA_CA:
            raise
    _completar_cadeia(host)
    return urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout, context=_ctx(host))


def get_json(url, params=None, headers=None, tentativas=3, timeout=120):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    h = dict(UA)
    h.update(headers or {})
    err = None
    for i in range(tentativas):
        try:
            with _abrir(url, h, timeout) as r:
                j = json.loads(r.read().decode("utf-8"))
            if isinstance(j, dict) and j.get("error"):
                raise RuntimeError(str(j["error"])[:200])
            return j
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"{url.split('?')[0]}: {err}")


def load(p, default=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(p, obj, indent=None):
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent, separators=None if indent else (",", ":"))
    os.replace(tmp, p)


def conferir(nome, antes, depois):
    if antes and abs(depois - antes) / antes > VARIACAO_MAX:
        raise RuntimeError(f"{nome}: {antes} → {depois} itens (variação acima de {int(VARIACAO_MAX * 100)}%). Gravação cancelada; confira a fonte.")


def bahia(B):
    return [r for g in B["uf"] for r in dec(g)]


# ---------------------------------------------------------------- mineração (ANM)
def atualizar_mineracao(B):
    ids = get_json(ANM + "/query", {"where": "1=1", "geometry": ",".join(map(str, BA_ENV)), "geometryType": "esriGeometryEnvelope",
                                    "inSR": 4326, "spatialRel": "esriSpatialRelIntersects", "returnIdsOnly": "true", "f": "json"})["objectIds"] or []
    ids.sort()
    BA = bahia(B)
    procs = []
    for i in range(0, len(ids), 400):
        j = get_json(ANM + "/query", {"objectIds": ",".join(map(str, ids[i:i + 400])), "outFields": "PROCESSO,FASE,SUBS,USO,NOME,AREA_HA,ULT_EVENTO,UF",
                                      "returnGeometry": "true", "outSR": 4326, "geometryPrecision": 5, "f": "json"})
        for f in j.get("features", []):
            a, g = f["attributes"], f.get("geometry") or {}
            rings = [np.array(r, dtype=float) for r in g.get("rings", []) if len(r) >= 3]
            if not rings:
                continue
            if a.get("UF") != "BA" and not pts_in_poly(np.vstack(rings), BA).any():
                continue
            procs.append((a, rings))
    antes = sum(len(load(f)["min"]) for f in glob.glob(os.path.join(D, "t", "*.json")))
    # cada polígono vai para a quadrícula de 1 grau onde fica o centro da sua caixa (como na base original)
    por_tile = {}
    for a, rings in procs:
        V = np.vstack(rings)
        cx, cy = (V[:, 0].min() + V[:, 0].max()) / 2, (V[:, 1].min() + V[:, 1].max()) / 2
        por_tile.setdefault(f"{math.floor(cx)}_{math.floor(cy)}", []).append((a, rings))
    depois = sum(len(v) for v in por_tile.values())
    conferir("Mineração", antes, depois)

    def idx(lista, v):
        v = v or "DADO NÃO CADASTRADO"
        if v not in lista:
            lista.append(v)
        return lista.index(v)

    nomes_pf = {}
    for f in glob.glob(os.path.join(D, "t", "*.json")):
        j = load(f)
        for m in j["min"]:
            if j["nome"][m[4]] == "#PF":
                nomes_pf[m[0]] = True
    tiles = {t[0]: t for t in B["tiles"]}
    for k, lst in por_tile.items():
        p = os.path.join(D, "t", k + ".json")
        j = load(p, {"min": [], "nome": [], "big": []})
        nome, mins = [], []
        for a, rings in sorted(lst, key=lambda x: str(x[0]["PROCESSO"])):
            nm = "#PF" if nomes_pf.get(a["PROCESSO"]) else (a.get("NOME") or "")
            if nm not in nome:
                nome.append(nm)
            mins.append([a["PROCESSO"], idx(B["fase"], a.get("FASE")), idx(B["subs"], a.get("SUBS")), idx(B["uso"], a.get("USO")),
                         nome.index(nm), round(float(a.get("AREA_HA") or 0), 2), a.get("ULT_EVENTO") or "", enc(rings)])
        j["min"], j["nome"] = mins, nome
        save(p, j)
        if k in tiles:
            tiles[k][1] = len(mins)
        else:
            B["tiles"].append([k, len(mins), 0, False])
    for k, t in tiles.items():  # quadrículas que ficaram sem processo
        if k not in por_tile and t[1]:
            p = os.path.join(D, "t", k + ".json")
            j = load(p, {"min": [], "nome": [], "big": []})
            j["min"], j["nome"] = [], []
            save(p, j)
            t[1] = 0
    return f"{len(procs)} processos"


# ---------------------------------------------------------------- CEFIR coletivo (SICAR + INEMA)
def wfs_todos(url, typename, filtro=None, version="2.0.0", passo=2000):
    feats, start = [], 0
    while True:
        p = {"service": "WFS", "version": version, "request": "GetFeature", "outputFormat": "application/json", "srsName": "EPSG:4326"}
        p["typeNames" if version.startswith("2") else "typeName"] = typename
        if filtro:
            p["CQL_FILTER"] = filtro
        if version.startswith("2"):
            p.update({"count": passo, "startIndex": start, "sortBy": "cod_imovel"})
        j = get_json(url, p, timeout=300)
        feats += j.get("features", [])
        if not version.startswith("2") or len(j.get("features", [])) < passo:
            return feats
        start += passo


def aneis(geom):
    if not geom:
        return []
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    return [np.array(r, dtype=float)[:, :2] for poly in polys for r in poly if len(r) >= 3]


def atualizar_cefir(B):
    sicar = wfs_todos(SICAR, "sicar:sicar_imoveis_ba", "tipo_imovel IN ('PCT','AST')")
    try:
        inema = wfs_todos(INEMA, "Vetor_Recortes_Tematicos:cefir_pct_territorio_inema", version="1.0.0")
        inema_ok = True
    except Exception:  # noqa: BLE001  (o INEMA costuma recusar acesso de fora do Brasil)
        inema, inema_ok = [], False
    conferir("CEFIR coletivo (SICAR)", len(B["carc"]), len(sicar))
    nomes = {}
    for f in inema:
        p = f["properties"]
        cod = (p.get("numero_car") or "").replace(".", "").strip()
        if cod:
            nomes[cod] = (p.get("denominaca") or "", p.get("tpo_segmen") or "", int(p.get("qtd_famili") or 0), f)
    old = {r[7]: r for r in B["carc"]}
    AS = [(a[0], Shape(a[3])) for a in B["as"]]

    def liga_as(rings):
        c = np.vstack(rings).mean(axis=0)
        for n, s in AS:
            if s.bb[0] <= c[0] <= s.bb[2] and s.bb[1] <= c[1] <= s.bb[3] and pts_in_poly(np.array([c]), s.rings)[0]:
                return n
        return ""

    novo, vistos = [], set()
    for f in sicar:
        p = f["properties"]
        cod, rings = p.get("cod_imovel"), aneis(f.get("geometry"))
        if not cod or not rings or cod in vistos:
            continue
        vistos.add(cod)
        o = old.get(cod)
        nm = nomes.get(cod)
        liga = o[9] if o else (liga_as(rings) if p.get("tipo_imovel") == "AST" else "")
        novo.append([p.get("tipo_imovel"), p.get("status_imovel") or "", p.get("condicao") or "", p.get("municipio") or "",
                     round(float(p.get("area") or 0), 1), round(float(p.get("m_fiscal") or 0), 2), (p.get("dat_criacao") or "")[:10], cod, enc(rings), liga,
                     nm[0] if nm else (o[10] if o and len(o) > 10 else ""), nm[1] if nm else (o[11] if o and len(o) > 11 else ""),
                     nm[2] if nm else (o[12] if o and len(o) > 12 else 0)])
    if not inema_ok:  # sem o INEMA, mantém os territórios que tinham vindo só dele
        for cod, o in old.items():
            if cod not in vistos and len(o) > 10 and o[10]:
                novo.append(o)
                vistos.add(cod)
    for cod, (n, s, fam, f) in nomes.items():  # territórios do INEMA que não estão no SICAR
        if cod in vistos:
            continue
        rings = aneis(f.get("geometry"))
        if rings:
            p = f["properties"]
            novo.append(["PCT", (p.get("status") or "")[:2].upper(), "", p.get("municipio") or "", round(float(p.get("area_regis") or 0), 1),
                         float(p.get("qtd_modfis") or 0), "", cod, enc(rings), "", n, s, fam])
    B["carc"] = novo
    if not inema_ok:
        return f"{len(novo)} CEFIR coletivos pelo SICAR; o INEMA não respondeu, então nomes, segmentos e famílias continuam os da leitura anterior (precisa rodar no computador para atualizar os nomes)"
    B["carcFonte"] = f"Nomes, segmentos e famílias dos CEFIR coletivos: INEMA/GeoBahia, camada Vetor_Recortes_Tematicos:cefir_pct_territorio_inema, lida em {dt.date.fromisoformat(hoje()).strftime('%d/%m/%Y')}"
    return f"{len(novo)} CEFIR coletivos ({sum(1 for r in novo if r[0] == 'PCT')} PCT)"


# ---------------------------------------------------------------- EPE (verificação)
def verificar_epe(F):
    assin = {}
    for s in EPE_SERVICOS:
        info = get_json(s, {"f": "json"})
        for L in info.get("layers", []):
            if L.get("subLayerIds"):
                continue
            j = get_json(f"{s}/{L['id']}/query", {"where": "1=1", "geometry": ",".join(map(str, BA_ENV)), "geometryType": "esriGeometryEnvelope",
                                                 "inSR": 4326, "spatialRel": "esriSpatialRelIntersects", "returnIdsOnly": "true", "f": "json"})
            ids = sorted(j.get("objectIds") or [])
            assin[f"{s.split('/services/')[1]}/{L['id']} {L.get('name', '')}"] = [len(ids), hashlib.md5(",".join(map(str, ids)).encode()).hexdigest()[:10]]
    ant = F.get("epeAssinatura")
    F["epeAssinatura"] = assin
    if ant and ant != assin:
        mud = [k for k in assin if ant.get(k) != assin[k]]
        F["bases"]["energia"]["mudancaDetectada"] = hoje()
        F["bases"]["energia"]["camadasMudaram"] = mud
        return f"a EPE publicou mudanças em {len(mud)} camada(s); a base de energia do app precisa ser recarregada"
    return "sem mudanças nas camadas da EPE" if ant else "assinatura das camadas da EPE registrada"


# ---------------------------------------------------------------- MapBiomas (anual)
def verificar_mapbiomas(F):
    H = {"tenant-id": "mapbiomas"}
    sk = "coverage_coverage-30m-droufo"
    L = get_json(MB_API + "/brazil/legends", {"subthemeKey": sk, "pageSize": 50}, H)
    lk = next((e["key"] for e in L.get("legends", []) if e.get("key", "").startswith("coverage")), L["legends"][0]["key"])
    M = F.setdefault("mapbiomas", {"ultimoAno": 2025})
    prox = M["ultimoAno"] + 1
    try:
        m = get_json(MB_API + "/brazil/maps/map", {"subthemeKey": sk, "legendKey": lk, "year": prox, "pixelValue": 3}, H, tentativas=1)
        tem = bool(m.get("url"))
    except Exception:  # noqa: BLE001
        tem = False
    M["verificadoEm"] = hoje()
    if tem:
        M["novoAnoDisponivel"] = prox
        return f"o MapBiomas já tem o ano {prox}: refazer a coleta de uso da terra, queimadas e desmatamento (cerca de 15 minutos no navegador)"
    return f"o MapBiomas ainda não publicou {prox}"


def main():
    modo = (sys.argv[1] if len(sys.argv) > 1 else "mensal").lower()
    data = os.environ.get("OT_DATA") or hoje()
    Bp, Fp = os.path.join(D, "base.json"), os.path.join(D, "fontes.json")
    B, F = load(Bp), load(Fp)
    ex = {"data": data, "modo": modo, "ok": [], "falhas": [], "avisos": []}
    tarefas = []
    if modo in ("mensal", "tudo"):
        tarefas += [("mineracao", atualizar_mineracao, True), ("cefir", atualizar_cefir, True), ("energia", verificar_epe, False)]
    if modo in ("anual", "tudo"):
        tarefas += [("mapbiomas", verificar_mapbiomas, False)]
    mudou = False
    for chave, fn, grava in tarefas:
        try:
            msg = fn(B) if grava else fn(F)
            ex["ok"].append(f"{chave}: {msg}")
            if grava:
                F["bases"][chave]["dataLeitura"] = data
                F["bases"][chave].pop("falhaEm", None)
                mudou = True
            elif "precisa" in msg or "refazer" in msg:
                ex["avisos"].append(msg)
            print("OK", chave, msg, flush=True)
        except Exception as e:  # noqa: BLE001
            ex["falhas"].append(f"{chave}: {e}")
            if chave in F["bases"]:
                F["bases"][chave]["falhaEm"] = data
            print("FALHA", chave, e, flush=True)
    if mudou:
        B["built"] = data
        save(Bp, B)
        F["versao"] = data
    F["atualizadoEm"] = data
    d0 = dt.date.fromisoformat(data)
    F["proximaAtualizacao"] = (dt.date(d0.year + (d0.month == 12), d0.month % 12 + 1, 1)).isoformat()
    F["execucoes"] = ([ex] + F.get("execucoes", []))[:24]
    save(Fp, F, indent=1)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"falhas={len(ex['falhas'])}\navisos={len(ex['avisos'])}\n")
    print(json.dumps(ex, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
