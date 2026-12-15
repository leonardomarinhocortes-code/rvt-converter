# -*- coding: utf-8 -*-
"""Leitura do stream Partitions/0: cadeia de marcadores + blocos gzip."""
from concurrent.futures import ThreadPoolExecutor
import os, struct, zlib
import rfa_io, objeto

PREFIXO = 8      # bytes iniciais do stream, antes do primeiro marcador
JANELA_MARCADOR = 65536
_N_THREADS = min(max((os.cpu_count() or 4), 2), 16)


def _gunzip_segmento(args):
    raw, p, tam_gz = args
    if tam_gz > 18 and p + tam_gz <= len(raw) and raw[p:p + 3] == b"\x1f\x8b\x08":
        try:
            x = zlib.decompress(memoryview(raw)[p + 10:p + tam_gz - 8], -15)
            crc, isz = struct.unpack_from("<II", raw, p + tam_gz - 8)
            if crc == (zlib.crc32(x) & 0xffffffff) and isz == (len(x) & 0xffffffff):
                return x, tam_gz
        except zlib.error:
            pass
    return rfa_io.gunzip_em(raw, p)


class Item(object):
    """Um pedaco do stream: marcador (objeto) ou bloco de dados."""
    def __init__(self, tipo, **kw):
        self.tipo = tipo
        self.__dict__.update(kw)


def ler(raw, esq):
    """Lista de itens na ordem do stream."""
    itens = []; tarefas = []
    p = PREFIXO
    n = len(raw)
    while p < n - 4:
        # marcadores tem poucas centenas de bytes: a janela evita copiar o resto do stream a cada marcador
        L = objeto.Leitor(esq, raw[p:p + JANELA_MARCADOR], adiado=True)
        try:
            arv = L.raiz()
        except Exception:
            break
        nome = esq.classes[arv[1]].nome
        itens.append(Item("marcador", nome=nome, arv=arv, pos=p, bruto=raw[p:p + L.p]))
        p += L.p
        if nome == "SegmentMarker":
            c = dict(arv[2][2])
            bits, nobj, tam, desc = [struct.unpack("<I", c[k])[0] for k in
                                     ("m_continuationBits", "m_objectCount", "m_segmentSize", "m_uncompressedSize")]
            itens[-1].campos = (bits, nobj, tam, desc)
            itens[-1].extra = b""
            if tam:
                extra = raw[p:p + 8]; p += 8    # tipo do segmento + zero (fora do catalogo)
                itens[-1].extra = extra
                tam_gz = tam - 8
                if tam_gz > 18 and p + tam_gz <= n and raw[p:p + 3] == b"\x1f\x8b\x08":
                    tarefas.append((len(itens), p, tam_gz))
                    itens.append(Item("bloco", dados=None, pos=p, comp=tam_gz,
                                      classe=struct.unpack("<I", extra[:4])[0], nobj=nobj, desc=desc))
                    p += tam_gz
                else:
                    dados, usados = rfa_io.gunzip_em(raw, p)
                    itens.append(Item("bloco", dados=dados, pos=p, comp=usados,
                                      classe=struct.unpack("<I", extra[:4])[0], nobj=nobj, desc=desc))
                    p += usados
    if tarefas:
        entradas = [(raw, pos_g, tg) for _, pos_g, tg in tarefas]
        if len(entradas) >= 4:
            with ThreadPoolExecutor(_N_THREADS) as ex:
                res = list(ex.map(_gunzip_segmento, entradas))
        else:
            res = [_gunzip_segmento(a) for a in entradas]
        for (idx, _, _), (dados, usados) in zip(tarefas, res):
            itens[idx].dados = dados
            itens[idx].comp = usados
    return itens, raw[p:]


LIMITE = 131072      # tamanho maximo de um bloco descompactado / pedaco de registro grande


def registros(blocos, classe, largura_id):
    """Registros de uma sequencia de blocos do mesmo tipo: lista de (id, corpo).
    blocos = [(bits, dados)]. bits: 4 = registros inteiros; 6 = comeco de registro grande;
    7 = meio; 5 = fim. Tipo 101 nao tem soma; 102/103 tem Adler-32 do corpo."""
    import zlib
    fid = "<q" if largura_id == 8 else "<i"
    cab = largura_id + (4 if classe == 101 else 8)
    out = []
    pend = None
    for bits, dados in blocos:
        if bits & 1:                                   # continuacao
            eid, soma, tam, corpo = pend
            falta = tam - len(corpo)
            corpo += dados[:falta]
            if bits & 2:
                pend = (eid, soma, tam, corpo); continue
            if struct.unpack_from("<I", dados, falta)[0] != tam or len(dados) != falta + 4:
                raise ValueError("fim de registro grande quebrado (id %d)" % eid)
            out.append((eid, bytes(corpo))); pend = None
            if soma is not None and soma != zlib.adler32(bytes(corpo)):
                raise ValueError("soma errada no registro grande %d" % eid)
            continue
        p = 0; n = len(dados)
        while p < n:
            eid = struct.unpack_from(fid, dados, p)[0]; p += largura_id
            soma = None
            if classe != 101:
                soma = struct.unpack_from("<I", dados, p)[0]; p += 4
            tam = struct.unpack_from("<I", dados, p)[0]; p += 4
            if bits & 2:
                pend = (eid, soma, tam, bytearray(dados[p:])); p = n; break
            corpo = dados[p:p + tam]; p += tam
            tam2 = struct.unpack_from("<I", dados, p)[0]; p += 4
            if tam2 != tam:
                raise ValueError("registro quebrado (id %d, tamanho %d/%d)" % (eid, tam, tam2))
            if soma is not None and soma != zlib.adler32(corpo):
                raise ValueError("soma errada no registro %d" % eid)
            out.append((eid, corpo))
    return out


def monta_blocos(regs, classe, largura_id):
    """Inverso de registros(): lista de (bits, n_objetos, dados, soma dos corpos)."""
    import zlib
    fid = "<q" if largura_id == 8 else "<i"
    blocos = []
    atual = bytearray(); n = 0; desc = 0

    def fecha():
        if n or atual:
            blocos.append((4, n, bytes(atual), desc))

    for eid, corpo in regs:
        cab = struct.pack(fid, eid)
        if classe != 101:
            cab += struct.pack("<I", zlib.adler32(corpo))
        cab += struct.pack("<I", len(corpo))
        tudo = cab + corpo + struct.pack("<I", len(corpo))
        if len(tudo) > LIMITE:
            fecha(); atual = bytearray(); n = 0; desc = 0
            pedacos = [corpo[i:i + LIMITE] for i in range(0, len(corpo), LIMITE)]
            for k, pc in enumerate(pedacos):
                ultimo = k == len(pedacos) - 1
                if k == 0:
                    blocos.append((6, 1, cab + pc, len(pc)))
                elif not ultimo:
                    blocos.append((7, 0, pc, len(pc)))
                else:
                    blocos.append((5, 0, pc + struct.pack("<I", len(corpo)), len(pc)))
            continue
        if len(atual) + len(tudo) > LIMITE:
            fecha(); atual = bytearray(); n = 0; desc = 0
        atual += tudo; n += 1; desc += len(corpo)
    fecha()
    return blocos
