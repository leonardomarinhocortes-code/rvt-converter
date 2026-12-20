# -*- coding: utf-8 -*-
"""Leitura e gravacao de arquivos do Revit (.rfa/.rvt) direto pelos bytes, sem abrir o Revit.

Camadas do arquivo:
  1. Conteiner OLE (arquivo composto), setores de 4096 bytes.
  2. Em cada stream, a cada 65.249 bytes os ultimos 353 sao o codigo de verificacao
     dos 64.896 bytes anteriores (resto da divisao por x^2805 + x^510 + 1).
  3. Dados em gzip (cabecalho de 10 bytes + deflate + CRC32 + tamanho).
"""
import io, os, shutil, struct, zlib
import olefile

UTIL = 64896          # bytes de dados por bloco
REG = 353             # bytes do codigo de verificacao
PAG = UTIL + REG      # 65249
GRAU = 2805
_REV = bytes(int("{:08b}".format(i)[::-1], 2) for i in range(256))
GZ_CAB = bytes.fromhex("1f8b080000000000000b")


# ---------------------------------------------------------------- codigo de verificacao
# Em GF(2)[x], (x^2805 + x^510 + 1)^(2^j) = x^(2805*2^j) + x^(510*2^j) + 1 divide pelo polinomio gerador:
# reduz ~522 mil bits em ~9 passos em vez de 228.
_PASSOS_2805 = tuple(((GRAU << j), (510 << j), (1 << (GRAU << j)) - 1) for j in range(7, -1, -1))


def _reduz(a):
    """a mod (x^2805 + x^510 + 1) em GF(2)."""
    for g, k, mask in _PASSOS_2805:
        while a.bit_length() > g:
            alto = a >> g
            a = (a & mask) ^ alto ^ (alto << k)
    return a


def codigo(bloco):
    """Registro de 353 bytes para um bloco de 64.896 bytes."""
    assert len(bloco) == UTIL
    # primeiro bit do bloco (bit menos significativo do byte 0) = termo de maior grau
    dr = int.from_bytes(bloco.translate(_REV), "big")
    pr = _reduz(dr << (GRAU + 12))
    return (pr << 7).to_bytes(REG, "big").translate(_REV)


# ---- ultimo bloco (parcial)
# O bloco cheio e um codigo de Hamming intercalado: x^2805 + x^510 + 1 = h(x^255) com h = x^11 + x^2 + 1,
# ou seja, 255 trilhas de 2047 bits. O ultimo bloco do stream (menor que 65.249 bytes) usa o mesmo esquema
# com h(x^d), h primitivo de grau m. Regra conferida em 3.056 streams de familias gravadas pelo Revit:
#   d = max(65, piso(8T / (2^m - 1)))      T = bytes do bloco (dados + paridade)
#   m sai de T (faixas abaixo). Paridade = m*d bits.
#   d > 65 ("cheio"): a palavra ocupa os primeiros d*(2^m-1) bits; sobram < 8 bits zero no fim
#                     (o Revit completa os dados com zeros ate encher as trilhas).
#   d = 65 ("encurtado"): a paridade termina no ultimo bit do bloco.
TRINOMIO = {3: 2, 4: 1, 5: 2, 6: 1, 7: 1, 9: 4, 11: 2, 2: 1}      # m -> a, com h = x^m + x^a + 1
# m = 2 (por ultimo, so se nenhum outro dividir): bloco de 25 bytes com 1 byte de dados, d = 65
# (projeto Revit 2024, Partitions/273)
# (m = 3 so aparece em blocos < 82 bytes gravados pelo rvtconvert; o gravador nao usa: nao esta em FAIXAS)
# Faixas de T vistas em ~2.500 familias; os tamanhos entre elas o Revit nunca gera, entao o gravador evita.
FAIXAS = ((82, 145, 4), (155, 307, 5), (309, 607, 6), (610, 1350, 7), (1357, 5174, 9), (5176, PAG - 1, 11))
# Streams que tem codigo de verificacao (os outros sao gravados como estao).
# folga minima (bits) entre o fim dos dados e a paridade no modo encurtado (ver _bloco_final)
# 64 nao basta: em 05/12/2026 duas particoes m=7 com 65 bits deram CArchiveException 105 no Revit 2024
# (varredura de T: 910-918 = folga <= 65 falha, 919+ = folga >= 73 abre). O proprio Revit grava no maximo 77.
FOLGA_ENCURTADO = 128
COM_CODIGO = ("Contents", "Formats/", "Global/", "Partitions/")


def tem_codigo(nome):
    return nome.startswith(COM_CODIGO)


def _forma_m(T, m, menos=0):
    d = max(65, (8 * T) // (2 ** m - 1)) - menos
    n = m * d; L = d * (2 ** m - 1)
    ini = L - n if L <= 8 * T else 8 * T - n
    return m, d, n, TRINOMIO[m] * d, L, ini


def _forma(T, bloco=None):
    """(m, d, n, k, L, inicio da paridade em bits) do ultimo bloco com T bytes, ou None se T nao e usado.
    Com `bloco`, um T fora das faixas e resolvido testando qual polinomio divide o bloco."""
    for a, b, m in FAIXAS:
        if a <= T <= b:
            return _forma_m(T, m)
    if bloco is not None:
        w = int.from_bytes(bloco.translate(_REV), "big")
        # d pode sair 1 abaixo da formula (o Revit quer d impar no modo cheio): bloco de 63 bytes com m=3, d=71
        # (biblioteca Steel Connections 2025 pt-BR, AS_EXT_BEAM_C)
        for menos in (0, 1):
            for m in TRINOMIO:
                f = _forma_m(T, m, menos)
                if f[5] > 0 and _reduz_tri(w, f[2], f[3]) == 0:
                    return f
    return None


def _reduz_tri(a, n, k):
    bl = a.bit_length()
    if bl <= n:
        return a
    j = 0
    while (n << (j + 1)) < bl:
        j += 1
    while j >= 0:
        g = n << j; kj = k << j; mask = (1 << g) - 1
        while a.bit_length() > g:
            alto = a >> g
            a = (a & mask) ^ alto ^ (alto << kj)
        j -= 1
    return a


def _bloco_final(dados):
    """Dados do ultimo bloco -> bloco completo (dados + zeros + paridade). None se nao cabe num bloco parcial."""
    D = len(dados)
    for T in range(max(D + FOLGA_ENCURTADO // 8, FAIXAS[0][0]), PAG):
        f = _forma(T)
        if f is None:
            continue
        m, d, n, k, L, ini = f
        if L <= 8 * T:
            # cheio: o Revit nunca deixa sobrar um byte inteiro fora da palavra e d e sempre impar
            # (1.663 de 1.663 casos; com d par o Revit 2024 deu "dados corrompidos")
            if 8 * T - L >= 8 or d % 2 == 0:
                continue
            # a folga minima vale tambem aqui: com 4 bits (m=11, d=207, T=52967) o Revit 2024 acusou "correcao
            # ambigua" e "arquivo curto" na particao (CArchiveException 105; biblioteca 2027 Lattice Girder)
            if ini - 8 * D < FOLGA_ENCURTADO:
                continue
        elif L - 8 * T < 63:
            # encurtado: o Revit sempre deixa >= 63 bits ate a palavra cheia (com 7 bits o Revit 2024
            # leu como cheio e deu "dados corrompidos")
            continue
        elif ini - 8 * D < FOLGA_ENCURTADO:
            # encurtado: com o campo de 13 bits zerado o leitor descarta os ultimos bits antes da paridade
            # (medido no Revit 2024: m=4 entre 5 e 12 bits, m=11 entre 46 e 53) -> folga folgada
            continue
        if 8 * D > ini:
            continue
        fim = ini + n                     # bit seguinte ao ultimo da paridade
        dp = int.from_bytes(dados.translate(_REV), "big") << (ini - 8 * D)   # dados com zeros ate `ini` bits
        r = _reduz_tri(dp << n, n, k)
        w = ((dp << n) | r) << (8 * T - fim)
        return w.to_bytes(T, "big").translate(_REV)
    return None


def _dados_do_final(bloco):
    """Tira a paridade do ultimo bloco (devolve os dados, com os zeros de enchimento)."""
    f = _forma(len(bloco), bloco)
    if f is None:
        raise ValueError("ultimo bloco com tamanho %d: codigo de verificacao nao reconhecido" % len(bloco))
    return bloco[:f[5] // 8]


def _final_ok(bloco):
    f = _forma(len(bloco), bloco)
    if f is None:
        return False
    m, d, n, k, L, ini = f
    w = int.from_bytes(bloco.translate(_REV), "big")
    return _reduz_tri(w, n, k) == 0


def tirar_codigos(raw):
    cheios = len(raw) // PAG
    out = [raw[i * PAG:i * PAG + UTIL] for i in range(cheios)]
    resto = raw[cheios * PAG:]
    if resto:
        out.append(_dados_do_final(resto))
    return b"".join(out)


def conferir_codigos(raw):
    """(blocos conferidos, blocos errados), incluindo o ultimo bloco parcial."""
    n = ruins = 0
    cheios = len(raw) // PAG
    for i in range(0, cheios * PAG, PAG):
        n += 1
        if codigo(raw[i:i + UTIL]) != raw[i + UTIL:i + PAG]:
            ruins += 1
    resto = raw[cheios * PAG:]
    if resto:
        n += 1
        if not _final_ok(resto):
            ruins += 1
    return n, ruins


def conferir_e_tirar_codigos(raw):
    """Confere a paridade e ja devolve (dados_sem_codigo, n_blocos, n_ruins) numa unica leitura."""
    n = ruins = 0
    cheios = len(raw) // PAG
    out = []
    for i in range(0, cheios * PAG, PAG):
        n += 1
        b = raw[i:i + UTIL]
        if codigo(b) != raw[i + UTIL:i + PAG]:
            ruins += 1
        out.append(b)
    resto = raw[cheios * PAG:]
    if resto:
        n += 1
        f = _forma(len(resto), resto)
        if f is None:
            ruins += 1
        else:
            if _reduz_tri(int.from_bytes(resto.translate(_REV), "big"), f[2], f[3]) != 0:
                ruins += 1
            out.append(resto[:f[5] // 8])
    return b"".join(out), n, ruins


def por_codigos(dados):
    out = []
    p = 0
    mv = memoryview(dados)       # sem copiar o resto do arquivo a cada bloco
    while len(dados) - p > 0:
        resto = bytes(mv[p:p + UTIL])
        if len(resto) < UTIL:
            fim = _bloco_final(resto)
            if fim is not None:
                out.append(fim)
                break
            resto = resto + bytes(UTIL - len(resto))   # nao cabe num bloco parcial: completa um cheio
        b = resto[:UTIL]
        out.append(b)
        out.append(codigo(b))
        p += UTIL
    return b"".join(out)


# ---------------------------------------------------------------- gzip
def gunzip_em(raw, j):
    """Descompacta o gzip que comeca em raw[j]. Devolve (dados, bytes usados)."""
    # Em pedacos de 256 KB: passar raw[j + 10:] inteiro copiava o resto do stream a cada bloco (e o unused_data
    # de novo), o que crescia ao quadrado numa particao grande (191 s so para descompactar um projeto de 119 MB).
    d = zlib.decompressobj(-15)
    mv = memoryview(raw); k = j + 10; partes = []
    while not d.eof:
        if k >= len(raw):
            raise ValueError("gzip truncado em %d" % j)
        partes.append(d.decompress(mv[k:k + 262144]))
        k = min(k + 262144, len(raw))
    x = b"".join(partes)
    fim = k - len(d.unused_data)
    crc, isz = struct.unpack_from("<II", raw, fim)
    if crc != zlib.crc32(x) or isz != len(x):
        raise ValueError("gzip com CRC/tamanho errado em %d" % j)
    return x, fim + 8 - j


def gzip_revit(dados, nivel=6):
    c = zlib.compressobj(nivel, zlib.DEFLATED, -15)
    return GZ_CAB + c.compress(dados) + c.flush() + struct.pack("<II", zlib.crc32(dados), len(dados))


# ---------------------------------------------------------------- conteiner
def ler_streams(caminho, bruto=False):
    """{nome: bytes} de todos os streams, ja sem os codigos de verificacao."""
    ole = olefile.OleFileIO(caminho)
    try:
        s = {"/".join(e): ole.openstream(e).read() for e in ole.listdir()}
    finally:
        ole.close()
    return s if bruto else {k: (tirar_codigos(v) if tem_codigo(k) else v) for k, v in s.items()}


def nome_particao(streams):
    """Nome do stream de elementos ("Partitions/<n>"; o numero varia de familia para familia)."""
    ns = [k for k in streams if k.startswith("Partitions/")]
    if len(ns) != 1:
        raise ValueError("esperava um stream Partitions/*, achei %d: %s" % (len(ns), ns))
    return ns[0]


class Bruto(bytes):
    """Stream ja com os codigos de verificacao: `gravar_streams` grava como esta."""


def gravar_streams(modelo, destino, streams):
    """Copia `modelo` para `destino` e regrava os streams dados ({nome: bytes sem codigos, ou Bruto})."""
    import pythoncom
    from win32com import storagecon as sc
    shutil.copyfile(modelo, destino)
    modo = sc.STGM_READWRITE | sc.STGM_SHARE_EXCLUSIVE
    stg = pythoncom.StgOpenStorage(destino, None, modo, None, 0)
    try:
        for nome, dados in streams.items():
            partes = nome.split("/")
            pai = stg
            for p in partes[:-1]:
                pai = pai.OpenStorage(p, None, modo, None, 0)
            st = pai.OpenStream(partes[-1], None, modo, 0)
            cheio = dados if isinstance(dados, Bruto) or not tem_codigo(nome) else por_codigos(dados)
            st.SetSize(len(cheio))
            st.Seek(0, 0)
            st.Write(cheio)
            st.Commit(0)
            st = None
            if pai is not stg:
                pai.Commit(0)
            pai = None
        stg.Commit(0)
    finally:
        stg = None
