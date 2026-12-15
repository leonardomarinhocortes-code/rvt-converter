# -*- coding: utf-8 -*-
"""Converte um lote de familias (.rfa) ou projetos (.rvt) e confere cada resultado relendo-o com o catalogo 2023.

Uso:  python lote.py <lista.txt | pasta> <pasta_saida> [processos]
      (lista.txt = um caminho de .rfa por linha)
Gera <pasta_saida>/relatorio.json e imprime o resumo.
"""
import collections, io, json, os, struct, subprocess, sys, time, traceback
from concurrent.futures import ThreadPoolExecutor

AQUI = os.path.dirname(os.path.abspath(__file__))
LIMITE_S = 4 * 3600      # projetos 2027 com 500 mil elementos levam ~50 min sozinhos


def verificar(caminho, progresso=None):
    """Rele o .rfa gerado com o catalogo 2023. Devolve lista de problemas (vazia = ok).
    progresso: f(fracao 0..1) opcional, chamada enquanto os elementos sao relidos."""
    import rfa_io, esquema, objeto, particao, catalogo
    from conversor import gz1, esquemas_es_do_arquivo
    prob = []
    bruto = rfa_io.ler_streams(caminho, bruto=True)
    S = {}
    for k, v in bruto.items():
        if rfa_io.tem_codigo(k):
            limpo, n, r = rfa_io.conferir_e_tirar_codigos(v)
            if r:
                prob.append("%s: %d de %d blocos com codigo errado" % (k, r, n))
            S[k] = limpo
        else:
            S[k] = v
    bruto = None
    fmt = gz1(S["Formats/Latest"])[1]
    E = catalogo.esquema_2023() if fmt == catalogo.catalogo_2023() else esquema.ler(fmt)
    objeto.ES_ESQUEMAS = esquemas_es_do_arquivo(S, E)

    def um(nome, x):
        try:
            L = objeto.Leitor(E, x, adiado=True); L.raiz()
        except Exception as e:
            prob.append("%s: %s" % (nome, str(e)[:150]))

    for nome in ("Global/Latest", "Global/ElemTable", "Global/History", "Global/PartitionTable",
                 "Global/DocumentIncrementTable", "Contents"):
        um(nome, gz1(S[nome])[1])
    x = gz1(S["Global/ContentDocuments"])[1]; p = 0; ndoc = 0
    try:
        while p < len(x) - 4:
            L = objeto.Leitor(E, x[p:p + 4096], adiado=True); L.raiz(); p += L.p
            if p >= len(x) - 4:
                break
            sz = struct.unpack_from("<I", x, p)[0]
            um("ContentDocuments[%d]" % ndoc, x[p + 4:p + 4 + sz]); ndoc += 1
            p += 4 + sz + 4
    except Exception as e:
        prob.append("ContentDocuments: %s" % str(e)[:150])
    docs = []
    for nome_p in sorted(k for k in S if k.startswith("Partitions/")):
        itens, _ = particao.ler(S[nome_p], E); ant = None
        for it in itens:
            if it.tipo == "marcador" and it.nome == "ContentMarker":
                docs.append(collections.OrderedDict())
            elif it.tipo == "bloco":
                docs[-1].setdefault(it.classe, []).append((ant.campos[0], it.dados))
            if it.tipo == "marcador":
                ant = it
    nreg = 0
    total = max(sum(len(x) for d in docs for bl in d.values() for _, x in bl), 1); feito = 0; prox = 0
    for nd, d in enumerate(docs):
        for cl, bl in d.items():
            try:
                regs = particao.registros(bl, cl, 4)
            except Exception as e:
                prob.append("Partitions doc %d tipo %d: %s" % (nd, cl, str(e)[:150])); continue
            for eid, corpo in regs:
                if not corpo:
                    continue
                nreg += 1
                feito += len(corpo)
                if progresso is not None and feito >= prox:
                    prox = feito + total // 100
                    progresso(min(feito / total, 1.0))
                try:
                    objeto.Leitor(E, corpo, adiado=True).raiz()
                except Exception as e:
                    prob.append("elemento %d (doc %d, tipo %d): %s" % (eid, nd, cl, str(e)[:120]))
    if nreg == 0:
        prob.append("nenhum elemento lido na particao")
    return prob


def um_arquivo(entrada, saida):
    """Roda dentro de um processo filho: converte, verifica, devolve dict."""
    sys.path.insert(0, AQUI)
    import conversor, rfa_io
    r = {"entrada": entrada, "saida": saida, "ok": False}
    t = time.time()
    try:
        S = rfa_io.ler_streams(entrada)
        import re
        b = S["BasicFileInfo"]
        m = re.search(r"Format: (\d{4})", b.decode("utf-16-le", "ignore") + b[1:].decode("utf-16-le", "ignore"))
        r["versao"] = m.group(1) if m else "?"
        c = conversor.converter_arquivo(entrada, saida)
        r["avisos"] = c.avisos
    except Exception as e:
        r["etapa"] = "conversao"
        r["erro"] = "%s: %s" % (type(e).__name__, str(e)[:300])
        r["onde"] = traceback.format_exc().strip().splitlines()[-3][:200]
        r["tempo"] = round(time.time() - t, 1)
        return r
    try:
        r["problemas"] = verificar(saida)
    except Exception as e:
        r["problemas"] = ["verificacao quebrou: %s: %s" % (type(e).__name__, str(e)[:200])]
    r["ok"] = not r["problemas"]
    r["etapa"] = "verificacao"
    r["tempo"] = round(time.time() - t, 1)
    return r


def rodar(entrada, saida):
    cmd = [sys.executable, os.path.abspath(__file__), "--um", entrada, saida]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=LIMITE_S, cwd=AQUI)
        linhas = [l for l in p.stdout.decode("utf-8", "replace").splitlines() if l.startswith("{")]
        if linhas:
            return json.loads(linhas[-1])
        return {"entrada": entrada, "ok": False, "etapa": "processo",
                "erro": p.stderr.decode("utf-8", "replace")[-300:]}
    except subprocess.TimeoutExpired:
        return {"entrada": entrada, "ok": False, "etapa": "processo", "erro": "passou de %d s" % LIMITE_S}


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    fonte, pasta, nproc = sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 8
    if os.path.isdir(fonte):
        arqs = [os.path.join(r, f) for r, _, fs in os.walk(fonte) for f in fs if f.lower().endswith((".rfa", ".rvt"))]
    else:
        arqs = [l.strip() for l in io.open(fonte, encoding="utf-8") if l.strip()]
    os.makedirs(pasta, exist_ok=True)
    usados = collections.Counter(); tarefas = []
    for a in arqs:
        base, ext = os.path.splitext(os.path.basename(a))
        usados[base] += 1
        nome = base + ("" if usados[base] == 1 else "_%d" % usados[base]) + "_R2023" + ext.lower()
        tarefas.append((a, os.path.join(pasta, nome)))
    res = []
    with ThreadPoolExecutor(nproc) as ex:
        for i, r in enumerate(ex.map(lambda t: rodar(*t), tarefas), 1):
            res.append(r)
            print("[%d/%d] %s %s" % (i, len(tarefas), "OK  " if r.get("ok") else "FALHA",
                                     os.path.basename(r["entrada"])), flush=True)
    json.dump(res, io.open(os.path.join(pasta, "relatorio.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    ok = sum(1 for r in res if r.get("ok"))
    print("\nRESUMO: %d de %d convertidas e relidas sem problema" % (ok, len(res)))


if __name__ == "__main__":
    if sys.argv[1] == "--um":
        sys.stdout.reconfigure(encoding="utf-8")       # o pai le em utf-8 (caminhos com emoji, chines etc.)
        sys.path.insert(0, AQUI)
        print(json.dumps(um_arquivo(sys.argv[2], sys.argv[3]), ensure_ascii=False))
    else:
        main()
