# -*- coding: utf-8 -*-
"""Catalogo de classes (stream Formats/Latest) <-> descricao em JSON.

O conversor precisa do catalogo do Revit 2023 para gravar a saida. Em vez de levar o stream copiado de um arquivo,
o projeto leva catalogo_2023.json: a lista de classes, campos, tipos e GUIDs descrita por nos (o formato esta em
FORMATO.md). Daqui sai o binario de novo, byte a byte igual ao que o Revit 2023.0 grava.

Uso:  python catalogo.py extrair <arquivo .rfa/.rvt> <saida.json>   # descreve o catalogo de um arquivo
      python catalogo.py conferir <arquivo .rfa/.rvt> [...]          # JSON -> binario -> JSON, byte a byte
"""
import io, json, os, struct, sys

AQUI = os.path.dirname(os.path.abspath(__file__))
JSON_2023 = os.path.join(AQUI, "catalogo_2023.json")
PRIMEIRO_NUMERO = 12        # numero da primeira classe (ordem de aparicao)


# ---------------------------------------------------------------- binario -> descricao
class _Leitor(object):
    def __init__(self, x):
        self.x = x; self.p = 0; self.prox = PRIMEIRO_NUMERO

    def _u(self, fmt, n):
        v = struct.unpack_from(fmt, self.x, self.p)[0]; self.p += n; return v

    def _texto(self, n):
        s = self.x[self.p:self.p + n]; self.p += n
        if len(s) != n:
            raise ValueError("catalogo truncado em %d" % self.p)
        return s.decode("latin-1")

    def classe(self):
        if self._u("<H", 2) != 0:
            raise ValueError("preambulo de classe diferente de zero em %d" % (self.p - 2))
        c = {"nome": self._texto(self._u("<H", 2))}
        num = self.prox; self.prox += 1
        c["base"] = self.ref()
        c["ver"] = self._u("<I", 4)
        campos = []
        for _ in range(self._u("<I", 4)):
            nome = self._texto(self._u("<I", 4))
            campos.append([nome, self.tipo()])
        c["campos"] = campos
        n = self._u("<I", 4)
        c["guids"] = [self.x[self.p + 16 * i:self.p + 16 * i + 16].hex() for i in range(n)]
        self.p += 16 * n
        return num, c

    def ref(self):
        t = self._u("<H", 2)
        if t & 0x8000:
            num, c = self.classe()
            if num != t & 0x7fff:
                raise ValueError("classe embutida %s com numero %d, esperado %d" % (c["nome"], num, t & 0x7fff))
            return {"def": c}
        return t

    def tipo(self):
        cod = self._u("<I", 4)
        k, f = cod & 0xff, (cod >> 8) & 0xff
        t = {"cod": "%08x" % cod}
        if (f & 0x50) == 0x10:
            t["qtd"] = self._u("<I", 4)
        if k == 0x0d:
            nome = self._texto(self._u("<I", 4))
            interno = self.tipo()
            t["interno"] = [nome, interno]
            ci = int(interno["cod"], 16)
            if ci & 0xff == 0x0e and (ci >> 8) & 0x0f == 0:
                t["ref_repetida"] = self._u("<H", 2)
        elif k == 0x0e and (f & 0x0f) == 0:
            t["ref"] = self.ref()
        return t


def descrever(x):
    """Descricao (dict) do catalogo binario descompactado."""
    L = _Leitor(x)
    classes = []
    while L.p < len(x) and x[L.p:].strip(b"\x00"):
        classes.append(L.classe()[1])
    return {"classes": classes, "zeros_no_fim": len(x) - L.p}


# ---------------------------------------------------------------- descricao -> binario
class _Gravador(object):
    def __init__(self):
        self.out = bytearray(); self.prox = PRIMEIRO_NUMERO

    def _texto(self, s, fmt):
        b = s.encode("latin-1"); self.out += struct.pack(fmt, len(b)) + b

    def classe(self, c):
        num = self.prox; self.prox += 1
        self.out += struct.pack("<H", 0)
        self._texto(c["nome"], "<H")
        self.ref(c["base"])
        self.out += struct.pack("<II", c["ver"], len(c["campos"]))
        for nome, tipo in c["campos"]:
            self._texto(nome, "<I")
            self.tipo(tipo)
        self.out += struct.pack("<I", len(c["guids"]))
        for g in c["guids"]:
            self.out += bytes.fromhex(g)
        return num

    def ref(self, r):
        if isinstance(r, dict):
            self.out += struct.pack("<H", 0x8000 | self.prox)
            self.classe(r["def"])
        else:
            self.out += struct.pack("<H", r)

    def tipo(self, t):
        self.out += struct.pack("<I", int(t["cod"], 16))
        if "qtd" in t:
            self.out += struct.pack("<I", t["qtd"])
        if "interno" in t:
            self._texto(t["interno"][0], "<I")
            self.tipo(t["interno"][1])
            if "ref_repetida" in t:
                self.out += struct.pack("<H", t["ref_repetida"])
        elif "ref" in t:
            self.ref(t["ref"])


def montar(desc):
    """Catalogo binario descompactado a partir da descricao."""
    g = _Gravador()
    for c in desc["classes"]:
        g.classe(c)
    return bytes(g.out) + bytes(desc["zeros_no_fim"])


_CACHE = {}
CACHE_BIN_2023 = os.path.join(AQUI, ".catalogo_2023.bin")


def _carregar_2023():
    if "2023" in _CACHE:
        return
    st = os.stat(JSON_2023)
    cab = b"RC23" + struct.pack("<QQ", int(st.st_mtime_ns), int(st.st_size))
    try:
        with open(CACHE_BIN_2023, "rb") as f:
            blob = f.read()
        if len(blob) >= 28 and blob[:20] == cab:
            n_raw, n_gz = struct.unpack_from("<II", blob, 20)
            if len(blob) == 28 + n_raw + n_gz:
                _CACHE["2023"] = blob[28:28 + n_raw]
                _CACHE["2023_gz"] = blob[28 + n_raw:]
                return
    except OSError:
        pass
    import rfa_io
    with io.open(JSON_2023, encoding="utf-8") as f:
        raw = montar(json.load(f))
    gz = rfa_io.gzip_revit(raw)
    _CACHE["2023"] = raw
    _CACHE["2023_gz"] = gz
    tmp = "%s.%d.%d.tmp" % (CACHE_BIN_2023, os.getpid(), id(gz))
    try:
        with open(tmp, "wb") as f:
            f.write(cab + struct.pack("<II", len(raw), len(gz)) + raw + gz)
        os.replace(tmp, CACHE_BIN_2023)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def catalogo_2023():
    """Bytes do catalogo do Revit 2023.0 (build 20211215), montados a partir de catalogo_2023.json."""
    _carregar_2023()
    return _CACHE["2023"]


def catalogo_2023_gz():
    """Stream gzip do catalogo do Revit 2023.0 ja compactado (evita recompactar a cada arquivo)."""
    _carregar_2023()
    return _CACHE["2023_gz"]


def esquema_2023():
    """esquema.Leitor do catalogo do Revit 2023.0 pre-lido em memoria."""
    if "2023_esq" not in _CACHE:
        import esquema
        _CACHE["2023_esq"] = esquema.ler(catalogo_2023())
    return _CACHE["2023_esq"]


def gravar_json(desc, caminho):
    with io.open(caminho, "w", encoding="utf-8", newline="\n") as f:
        f.write(u"{\n\"zeros_no_fim\": %d,\n\"classes\": [\n" % desc["zeros_no_fim"])
        f.write(u",\n".join(json.dumps(c, ensure_ascii=False, separators=(",", ":")) for c in desc["classes"]))
        f.write(u"\n]\n}\n")


def _do_arquivo(caminho):
    import rfa_io
    from conversor import gz1
    return gz1(rfa_io.ler_streams(caminho)["Formats/Latest"])[1]


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "extrair":
        gravar_json(descrever(_do_arquivo(sys.argv[2])), sys.argv[3])
    elif len(sys.argv) >= 3 and sys.argv[1] == "conferir":
        for arq in sys.argv[2:]:
            x = _do_arquivo(arq)
            ok = montar(json.loads(json.dumps(descrever(x)))) == x
            print("%-4s %s (%d bytes)" % ("OK" if ok else "DIFERE", os.path.basename(arq), len(x)))
    else:
        print(__doc__)
        sys.exit(1)
