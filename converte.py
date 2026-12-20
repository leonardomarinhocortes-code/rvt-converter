# -*- coding: utf-8 -*-
"""Regrava uma arvore de objetos lida num catalogo (origem) no formato de outro catalogo (destino),
com transcodificador binario direto (zero AST) para o caminho comum e fallback transparente para Gravador."""
import struct
import objeto
import regras

TAM = objeto.TAM
_TAM_GET = TAM.get
_U16 = struct.Struct("<H").unpack_from
_U32 = struct.Struct("<I").unpack_from
_I32 = struct.Struct("<i").unpack_from
_I64 = struct.Struct("<q").unpack_from
_PACK_H = struct.Struct("<H").pack
_PACK_I = struct.Struct("<i").pack
_PACK_U32 = struct.Struct("<I").pack
_PACK_Q = struct.Struct("<q").pack
_MULTI_Q_I = {k: (struct.Struct("<%dq" % k).unpack_from, struct.Struct("<%di" % k).pack) for k in range(2, 17)}

_NAO_DADO = object()

RENOMEADOS = {}


class Gravador(object):
    def __init__(self, e_src, e_dst, regras=None):
        self.r = regras
        self.cls_atual = self.campo_atual = None
        self.s = e_src
        self.d = e_dst
        self.out = bytearray()
        self.fila = []
        self.ids = {}
        self.prox = None
        self.primeiro = None
        self.declarados = set()
        self.fantasmas = set()
        self.avisos = {}
        self.rastro = [] if objeto.RASTRO else None
        self.sem_classe = False
        self.descartados = set()
        self._rapido_1niv = e_src.__dict__.setdefault(("_grav_1niv", id(e_dst)), {})
        self._planos = e_src.__dict__.setdefault(("_planos", id(e_dst)), {})

    def aviso(self, chave):
        self.avisos[chave] = self.avisos.get(chave, 0) + 1

    def w32(self, v):
        self.out += _PACK_U32(v & 0xffffffff)

    # ---- valores
    def padrao(self, t, onde=""):
        cod = t[0]; k = cod & 0xff; f = (cod >> 8) & 0xff
        if (f & 0x50) == 0x10:
            for _ in range(t[1]):
                self.padrao_um(t, onde)
        elif f & 0x40:
            self.out += b"\x00\x00\x00\x00"
        else:
            self.padrao_um(t, onde)

    def padrao_um(self, t, onde=""):
        cod = t[0]; k = cod & 0xff; f = (cod >> 8) & 0xff
        if k == 0x0d:
            self.padrao(t[-1][1], onde)
        elif k == 0x0e:
            if f & 0x0f == 0:
                self.objeto(None, t[-1], onde)
            else:
                self.out += b"\x00\x00\x00\x00"
        elif k == 0x08:
            self.out += b"\x00\x00\x00\x00"
        else:
            self.out += b"\0" * TAM[k]

    def simples(self, v, k, onde=""):
        if type(v) is bytes and k != 0x0a and _TAM_GET(k) == len(v):
            self.out += v; return
        if isinstance(v, tuple) and v[0] == "s":
            if k != 0x08:
                self.aviso("texto virou %02x em %s" % (k, onde)); self.out += b"\0" * TAM.get(k, 4); return
            self.out += _PACK_U32(len(v[1]) // 2) + v[1]; return
        if isinstance(v, tuple) and v[0] == "int":
            self.out += struct.pack({1: "<b", 2: "<h", 4: "<i", 8: "<q"}[TAM[k]], v[1]); return
        if not isinstance(v, (bytes, bytearray)):
            self.aviso("valor %s onde era simples %02x: %s" % (v[0], k, onde))
            self.out += b"\0" * TAM.get(k, 4); return
        n = _TAM_GET(k)
        if k == 0x0a:
            num = _U16(v, 0)[0]
            alvo = self.d.por_nome.get(self.s.classes[num].nome) if num in self.s.classes else None
            if num and alvo is None:
                self.aviso("classe sem equivalente (numero): %s" % (self.s.classes[num].nome if num in self.s.classes else num))
                self.sem_classe = True
            self.out += _PACK_H(alvo.num if alvo else 0)
        elif n == len(v):
            self.out += v
        elif n == 4 and len(v) == 8:
            q = _I64(v, 0)[0]
            if not -0x80000000 <= q <= 0xffffffff:
                self.aviso("id nao cabe em 32 bits: %s" % onde)
            self.out += _PACK_U32(q & 0xffffffff)
        elif n == 8 and len(v) == 4:
            self.out += _PACK_Q(_I32(v, 0)[0])
        else:
            self.aviso("tamanho %d -> %s em %s" % (len(v), n, onde)); self.out += b"\0" * (n or 0)

    def um(self, v, t, onde=""):
        cod = t[0]; k = cod & 0xff; f = (cod >> 8) & 0xff
        if k == 0x0d:
            self.valor(v, t[-1][1], onde)
        elif k == 0x0e:
            sub = f & 0x0f
            if sub == 0:
                self.objeto(v, t[-1], onde)
            elif sub == 3:
                self.w_ref(v[1] if v and v[0] == "ref" else 0)
            else:
                self.ponteiro(v, onde)
        else:
            self.simples(v, k, onde)

    def valor(self, v, t, onde=""):
        cod = t[0]
        if type(v) is bytes and not cod & 0x5000:
            k = cod & 0xff
            if k != 0x0a and _TAM_GET(k) == len(v):
                self.out += v; return
        if isinstance(v, tuple) and v and v[0] == "raw":
            self.out += v[1]; return
        f = (cod >> 8) & 0xff
        if (f & 0x50) == 0x10:
            itens = v[1] if isinstance(v, tuple) and v[0] == "fixo" else []
            for i in range(t[1]):
                if i < len(itens): self.um(itens[i], t, onde)
                else: self.padrao_um(t, onde)
            if len(itens) != t[1]: self.aviso("vetor fixo %d -> %d em %s" % (len(itens), t[1], onde))
        elif f & 0x40 and (cod & 0xff) != 0x08:
            if not (isinstance(v, tuple) and v[0] == "vet"):
                self.aviso("esperava vetor em %s" % onde); self.w32(0); return
            itens = self.r.filtra(self.cls_atual, self.campo_atual, v[1]) if self.r else v[1]
            fica = []
            descartados = self.descartados
            for it in itens:
                ti = type(it)
                if ti is list and it and it[0] == "novo" and self.sem_destino(it[2]):
                    self.aviso("item de classe sem equivalente tirado da lista: %s" % self.s.classes[it[2]].nome)
                    if it[1] != 0xffffffff:
                        descartados.add(it[1])
                    continue
                if ti is tuple and it and it[0] == "ja" and it[1] in descartados:
                    continue
                fica.append(it)
            self.w32(len(fica))
            for it in fica:
                self.um(it, t, onde)
        else:
            self.um(v, t, onde)

    def ponteiro(self, v, onde=""):
        if v is None or v[0] == "nulo":
            self.out += b"\x00\x00\x00\x00"; return
        v0 = v[0]
        if v0 == "ja":
            if v[1] in self.descartados:
                self.out += b"\x00\x00\x00\x00"
            else:
                self.w_ref(v[1])
            return
        if v0 == "novo_dst":
            alvo = self.d.por_nome[v[1]]
            self.out += b"\xff\xff\xff\xff" + _PACK_H(alvo.num)
            self.fila.append((None, alvo.num, (onde + "->") if onde else "")); return
        if v0 == "es":
            self.out += b"\xff\xff\xff\xff" + v[1]
            if len(v) > 2 and v[2] is not None:
                self.fila.append((("es", v[2]), None, (onde + "->") if onde else ""))
            return
        if v0 != "novo":
            self.aviso("ponteiro com %s em %s" % (v0, onde)); self.out += b"\x00\x00\x00\x00"; return
        _, m, num, corpo = v
        nome = self.s.classes[num].nome
        alvo = self.d.por_nome.get(regras.CLASSES_TROCADAS.get(nome, nome))
        if alvo is None:
            self.aviso("classe sem equivalente: %s" % nome)
            if m != 0xffffffff:
                self.descartados.add(m)
            self.out += b"\x00\x00\x00\x00"; return
        self.out += _PACK_U32(self.numera(m) & 0xffffffff) + _PACK_H(alvo.num)
        self.fila.append((corpo, alvo.num, (onde + "->") if onde else ""))

    def _proximo(self):
        if self.prox is None:
            self.prox = self.primeiro
        novo = self.prox; self.prox += 1
        return novo

    def numera(self, m):
        if m == 0xffffffff:
            return m
        self.declarados.add(m)
        if m not in self.ids:
            self.ids[m] = self._proximo()
        return self.ids[m]

    def w_ref(self, m):
        if m == 0 or m == 0xffffffff or self.primeiro is None or m < self.primeiro:
            self.out += _PACK_U32(m & 0xffffffff); return
        if m not in self.ids:
            if m in self.fantasmas:
                self.aviso("referencia a objeto que saiu"); self.out += b"\x00\x00\x00\x00"; return
            self.ids[m] = self._proximo()
        self.out += _PACK_U32(self.ids[m] & 0xffffffff)

    def sem_destino(self, num):
        nome = self.s.classes[num].nome
        return self.d.por_nome.get(regras.CLASSES_TROCADAS.get(nome, nome)) is None

    def objeto(self, v, num, onde=""):
        c = self.d.classes[num]
        if v and v[0] == "int":
            if c.base or len(c.campos) != 1:
                self.aviso("inteiro em classe %s" % c.nome); v = None
            else:
                self.valor(v, c.campos[0][1], onde); return
        if self.rastro is None and type(v) is tuple and len(v) == 3 and v[0] == "obj":
            b_num0 = v[1]; cs0 = v[2]
            p1 = self._rapido_1niv.get((num, b_num0))
            if p1 is not None and len(cs0) == len(p1[0]) and all(k == n for (k, _), n in zip(cs0, p1[0])):
                tag = p1[3]
                if tag == 1:
                    b0 = cs0[0][1]
                    if type(b0) is bytes:
                        if len(b0) == 4:
                            self.out += b0; return
                        if len(b0) == 8:
                            q = _I64(b0, 0)[0]
                            if -0x80000000 <= q <= 0xffffffff:
                                self.out += _PACK_U32(q & 0xffffffff); return
                elif tag == 2:
                    s0 = cs0[0][1]
                    if type(s0) is tuple and len(s0) == 2 and s0[0] == "s":
                        self.out += _PACK_U32(len(s0[1]) // 2) + s0[1]; return
                if p1[4]:
                    self.aviso(p1[4])
                r = self.r; campos0 = None
                for cn, nm, t, _, i, pos, renomeado, troca in p1[1]:
                    if i is not None:
                        val = cs0[pos][1]
                        if renomeado:
                            fn = regras.ADAPTA.get((cn, nm))
                            val = fn(val) if fn else self.adapta(val, t)
                        if troca and r:
                            val = r.troca(cn, nm, val)
                        self.cls_atual = cn; self.campo_atual = nm
                        self.valor(val, t, "")
                    else:
                        if campos0 is None:
                            campos0 = dict(cs0)
                        self.aviso("campo novo no destino: %s.%s" % (cn, nm))
                        fn = regras.DERIVADOS_VALOR.get((cn, nm))
                        val = fn(campos0, self.s) if fn else None
                        if val is not None:
                            self.cls_atual = cn; self.campo_atual = nm
                            self.valor(val, t, "")
                            continue
                        fixo = regras.PADROES.get((cn, nm))
                        if (cn, nm) in regras.DERIVADOS:
                            fixo = regras.DERIVADOS[(cn, nm)](campos0)
                        if fixo is not None:
                            self.out += fixo
                        else:
                            self.padrao(t, "")
                for cn, nm in p1[2]:
                    self.aviso("campo descartado: %s.%s" % (cn, nm))
                return
        niveis = []
        b = v
        s_classes = self.s.classes
        nomes_por_cls = self.s.__dict__.setdefault("_nomes_nivel", {})
        while type(b) is tuple and b and b[0] == "obj":
            b_num = b[1]; cs = b[2]
            info = nomes_por_cls.get((b_num, len(cs)))
            if info is None or not all(k == n for (k, _), n in zip(cs, info[1])):
                nomes = tuple(n for n, _ in cs)
                pb = (len(nomes) - 1 - nomes[::-1].index("<base>")) if "<base>" in nomes else -1
                cn_s = s_classes[b_num].nome
                if info is None:
                    # So cacheia se os nomes baterem com o padrao da classe (arvores montadas manualmente podem variar)
                    padrao_cls = tuple((["<base>"] if s_classes[b_num].base else []) +
                                       [nm for nm, tp in s_classes[b_num].campos if not objeto.nao_gravado(tp)])
                    if nomes == padrao_cls:
                        nomes_por_cls[(b_num, len(cs))] = (cn_s, nomes, pb)
            else:
                cn_s, nomes, pb = info
            niveis.append((cn_s, cs, nomes))
            b = cs[pb][1] if pb >= 0 else None
        if v and niveis and niveis[0][0] != c.nome and regras.CLASSES_TROCADAS.get(niveis[0][0]) != c.nome:
            self.aviso("classe %s gravada como %s" % (niveis[0][0], c.nome))
        chave = (num, tuple((n, ns) for n, _, ns in niveis))
        plano = self._planos.get(chave)
        if plano is None:
            plano = self._planos[chave] = self._plano(c, niveis)
        passos, descartados = plano
        info_0 = nomes_por_cls.get((v[1], len(v[2]))) if (type(v) is tuple and len(v) == 3 and v[0] == "obj") else None
        if (self.rastro is None and info_0 is not None
                and len(niveis) == 1 and not s_classes[v[1]].base
                and niveis[0][2] == info_0[1] and (num, v[1]) not in self._rapido_1niv):
            av_c = ("classe %s gravada como %s" % (niveis[0][0], c.nome)
                    if niveis[0][0] != c.nome and regras.CLASSES_TROCADAS.get(niveis[0][0]) != c.nome else None)
            tag = 0
            if not av_c and not descartados and len(passos) == 1 and passos[0][4] == 0 and passos[0][5] == 0 and not passos[0][7]:
                t0 = passos[0][2][0]
                if not (t0 & 0x5000) and (t0 & 0xff) in (0x04, 0x05) and (not passos[0][6] or (passos[0][0], passos[0][1]) not in regras.ADAPTA):
                    tag = 1
                elif (t0 & 0xff) == 0x08 and ((t0 >> 8) & 0x50) != 0x10 and not passos[0][6]:
                    tag = 2
            self._rapido_1niv[(num, v[1])] = (niveis[0][2], passos, descartados, tag, av_c)
        tem_origem = bool(v)
        rastro = self.rastro; r = self.r
        campos0 = None
        for cn, nm, t, ponto, i, pos, renomeado, troca in passos:
            o = (onde + ponto) if onde else ""
            if rastro is not None:
                rastro.append((len(self.out), o))
            if i is not None:
                val = niveis[i][1][pos][1]
                if renomeado:
                    fn = regras.ADAPTA.get((cn, nm))
                    val = fn(val) if fn else self.adapta(val, t)
                if troca and r:
                    val = r.troca(cn, nm, val)
                self.cls_atual = cn; self.campo_atual = nm
                self.valor(val, t, o)
            else:
                if campos0 is None:
                    campos0 = {}
                    for _, cs, _ in reversed(niveis):
                        campos0.update(cs)
                if tem_origem:
                    self.aviso("campo novo no destino: %s.%s" % (cn, nm))
                fn = regras.DERIVADOS_VALOR.get((cn, nm))
                val = fn(campos0, self.s) if fn else None
                if val is not None:
                    self.cls_atual = cn; self.campo_atual = nm
                    self.valor(val, t, o)
                    continue
                fixo = regras.PADROES.get((cn, nm))
                if (cn, nm) in regras.DERIVADOS:
                    fixo = regras.DERIVADOS[(cn, nm)](campos0)
                if fixo is not None:
                    self.out += fixo
                else:
                    self.padrao(t, o)
        for cn, nm in descartados:
            self.aviso("campo descartado: %s.%s" % (cn, nm))

    def _plano(self, c, niveis):
        dicts = [{n: j for j, n in enumerate(nomes)} for _, _, nomes in niveis]
        usados = set(); passos = []

        def escreve(c):
            if c.base:
                escreve(self.d.classes[c.base])
            ordem = sorted(range(len(niveis)), key=lambda i: 0 if regras.CLASSES_TROCADAS.get(
                niveis[i][0], niveis[i][0]) == c.nome or niveis[i][0] == c.nome else 1)
            for nm, t in c.campos:
                achado = None
                for i in ordem:
                    campos = dicts[i]
                    orig = nm if nm in campos and (i, nm) not in usados else self.de_para(c.nome, nm, campos)
                    if orig is not None and (i, orig) not in usados:
                        achado = (i, orig); break
                troca = regras.troca_mexe(c.nome, nm)
                if achado is not None:
                    usados.add(achado)
                    passos.append((c.nome, nm, t, "." + nm, achado[0], dicts[achado[0]][achado[1]],
                                   achado[1] != nm, troca))
                else:
                    passos.append((c.nome, nm, t, "." + nm, None, None, False, troca))

        escreve(c)
        descartados = [(niveis[i][0], nm) for i, d in enumerate(dicts) for nm in d
                       if nm != "<base>" and (i, nm) not in usados]
        return passos, descartados

    def de_para(self, classe, nm, campos):
        if nm + "64" in campos:
            return nm + "64"
        alt = regras.RENOMEADOS.get((classe, nm))
        if alt in campos:
            return alt
        for suf in ("XYZ", "Native", "AString"):
            if nm + suf in campos:
                return nm + suf
        baixo = nm.lower()
        for k in campos:
            if k.lower() == baixo:
                return k
        return None

    def adapta(self, val, t):
        k = t[0] & 0xff; f = (t[0] >> 8) & 0xff
        if not (isinstance(val, tuple) and val and val[0] == "obj") and not isinstance(val, (bytes, tuple)):
            return val
        nome_src = self.s.classes[val[1]].nome if isinstance(val, tuple) and val and val[0] == "obj" else None
        if k == 0x07 and (f & 0x50) == 0x10 and nome_src == "XYZ":
            return dict(val[2])["m_xyz"]
        if k == 0x0e and (f & 0x0f) == 0:
            alvo = self.d.classes[t[-1]].nome
            if alvo == "LongPair" and isinstance(val, bytes) and len(val) == 8:
                return ("raw", val)
            if alvo == "GUIDvalue" and isinstance(val, tuple) and val[0] == "s":
                import uuid
                try:
                    return ("raw", uuid.UUID(val[1].decode("utf-16-le").strip("{}")).bytes_le)
                except ValueError:
                    self.aviso("texto que nao e GUID virou GUID nulo")
                    return ("raw", bytes(16))
            if alvo == "ElementId" and nome_src == "AggregatedParameter":
                cam = dict(val[2]).get("m_paramIdPath")
                if isinstance(cam, tuple) and cam[0] == "vet" and cam[1]:
                    if len(cam[1]) > 1:
                        self.aviso("parametro agregado com %d niveis: ficou so o primeiro" % len(cam[1]))
                    return cam[1][0]
                return ("int", -1)
            if alvo == "XYZ" and isinstance(val, tuple) and val[0] == "fixo":
                return ("raw", b"".join(val[1]))
        return val

    @staticmethod
    def _menor_numero(obj):
        menor = None; pilha = [obj]; push = pilha.append; ext = pilha.extend
        while pilha:
            v = pilha.pop()
            tv = type(v)
            if tv is list:
                if v and v[0] == "novo":
                    if v[1] != 0xffffffff and (menor is None or v[1] < menor):
                        menor = v[1]
                    push(v[3])
            elif tv is tuple and v:
                v0 = v[0]
                if v0 == "obj":
                    for _, x in v[2]:
                        if type(x) is tuple or type(x) is list:
                            push(x)
                elif v0 == "vet" or v0 == "fixo":
                    ext(v[1])
        return menor

    def raiz(self, arv, primeiro=_NAO_DADO):
        out = self._raiz(arv, primeiro)
        fantasmas = {m for m in self.ids if m not in self.declarados}
        if fantasmas:
            self.__init__(self.s, self.d, self.r)
            self.fantasmas = fantasmas
            out = self._raiz(arv, primeiro)
        return out

    def _raiz(self, arv, primeiro=_NAO_DADO):
        _, num, obj = arv
        self.primeiro = self._menor_numero(obj) if primeiro is _NAO_DADO else primeiro
        alvo = self.d.por_nome[self.s.classes[num].nome]
        self.out += _PACK_H(alvo.num)
        self.objeto(obj, alvo.num, alvo.nome)
        fila = self.fila
        qi = 0
        while qi < len(fila):
            corpo, n, onde = fila[qi]
            qi += 1
            if n is None and corpo and corpo[0] == "es":
                for k, b in corpo[1]:
                    if k == "id":
                        b = _PACK_I((_I64(b, 0) if len(b) == 8 else _I32(b, 0))[0])
                    self.out += b
                continue
            self.objeto(corpo, n, onde)
        return bytes(self.out)


# ================================================================ Transcodificador binario direto (Zero-AST)
class _FallbackAST(Exception):
    """Sinaliza registro que usa regra/adaptacao de AST; processado de forma transparente por Leitor + Gravador."""


_VETORES_COM_REGRA = {
    ("CategoryTracking", "m_gstyleData"),
    ("ElementTracking", "m_elems"),
    ("ElementTrackingData", "m_elems"),
    ("UniqueElementsTracking", "m_elemIds"),
    ("ElementIdIndexPairSet", "m_data"),
    ("FamilyParamsOrderCell", "m_sortedParams"),
    ("ADocument", "m_storedByRevitBuild"),
    ("DocumentHistory", "m_upgradeVersions"),
}
_NOMES_VETOR_COM_REGRA = {"m_formatOptionsMap", "m_categoryIds", "m_oaDrawFilters"}


def _compactar_trans_ops(ops):
    """Funde copias fixas consecutivas, skips consecutivos, constantes consecutivas e sequencias de int64->int32."""
    etapa1 = []
    for op in ops:
        if type(op) is int:
            if etapa1 and type(etapa1[-1]) is int:
                etapa1[-1] += op
            else:
                etapa1.append(op)
        elif op[0] == 1 and etapa1 and type(etapa1[-1]) is tuple and etapa1[-1][0] == 1:
            etapa1[-1] = (1, etapa1[-1][1] + op[1])
        elif op[0] == 2 and etapa1 and type(etapa1[-1]) is tuple and etapa1[-1][0] == 2:
            etapa1[-1] = (2, etapa1[-1][1] + op[1])
        else:
            etapa1.append(op)
    out = []
    i = 0; n = len(etapa1)
    while i < n:
        op = etapa1[i]
        if type(op) is tuple and op[0] == 3:
            j = i + 1
            while j < n and type(etapa1[j]) is tuple and etapa1[j][0] == 3 and (j - i) < 16:
                j += 1
            cnt = j - i
            if cnt >= 2:
                uq, pi = _MULTI_Q_I[cnt]
                out.append((4, cnt, uq, pi))
                i = j
                continue
        out.append(op)
        i += 1
    return tuple(out)


def _sem_ponteiro(ops):
    """True se as ops nao tocam ponteiros/refs/ElemTable nem pares recursivos (seguras para gravar fora de ordem)."""
    for op in ops:
        if type(op) is int:
            continue
        k = op[0]
        if k in (8, 9, 16, 17):
            return False
        if k in (14, 15) and not _sem_ponteiro(op[1]):
            return False
        if k == 18 and not all(_sem_ponteiro(x) for x in op[1]):
            return False
    return True


def _compilar_transcodificador(ea, eb):
    chave_cache = ("_trans_v1", id(eb))
    cached = ea.__dict__.get(chave_cache)
    if cached is not None:
        return cached

    g_ref = Gravador(ea, eb)
    # Mapa de numero de classe 0x0a (sem CLASSES_TROCADAS, igual a Gravador.simples)
    mapa_0a = {}
    for snum, sc in ea.classes.items():
        dc = eb.por_nome.get(sc.nome)
        if dc is not None:
            mapa_0a[snum] = _PACK_H(dc.num)

    pares = {}       # (src_num, dst_num) -> (ops_tuple, avisos_dict) ou None (requer AST)
    em_curso = set()
    pulando = set()  # classes embutidas sendo descartadas agora (arvore que contem a si mesma -> AST)

    def skip_ops_um(t):
        """Ops para descartar um item da origem (None se puder conter ponteiro dono)."""
        cod = t[0]; k = cod & 0xff; f = (cod >> 8) & 0xff
        if k == 0x0d:
            return skip_ops_valor(t[-1][1])
        if k == 0x0e:
            sub = f & 0x0f
            if sub == 0:
                c = ea.classes.get(t[-1])
                if c is None or c.num in pulando:
                    return None
                pulando.add(c.num)
                try:
                    res = []
                    if c.base:
                        sb = skip_ops_um((0x0e, c.base))
                        if sb is None:
                            return None
                        res.extend(sb)
                    for _, tc in c.campos:
                        if not objeto.nao_gravado(tc):
                            sv = skip_ops_valor(tc)
                            if sv is None:
                                return None
                            res.extend(sv)
                    return res
                finally:
                    pulando.discard(c.num)
            if sub == 3:
                return [(1, 4)]
            return None   # ponteiro dono mudaria a fila/numeracao -> deixa para o AST
        if k == 0x08:
            return [(6,)]
        tam = _TAM_GET(k)
        return [(1, tam)] if tam is not None else None

    def skip_ops_valor(t):
        cod = t[0]; f = (cod >> 8) & 0xff
        if (f & 0x50) == 0x10:
            sub = skip_ops_um(t)
            if sub is None:
                return None
            sub_c = _compactar_trans_ops(sub)
            if len(sub_c) == 1 and type(sub_c[0]) is tuple and sub_c[0][0] == 1:
                return [(1, t[1] * sub_c[0][1])]
            return list(sub_c) * t[1]
        if f & 0x40 and (cod & 0xff) != 0x08:
            sub = skip_ops_um(t)
            if sub is None:
                return None
            sub_c = _compactar_trans_ops(sub)
            if len(sub_c) == 1 and type(sub_c[0]) is tuple and sub_c[0][0] == 1:
                return [(11, sub_c[0][1])]
            return [(15, sub_c)]
        return skip_ops_um(t)

    def bytes_padrao(cn, nm, t_dst):
        fixo = regras.PADROES.get((cn, nm))
        if fixo is not None:
            return fixo
        gt = Gravador(ea, eb)
        gt.padrao(t_dst, "")
        return bytes(gt.out)

    def desempacota_composto(t):
        while (t[0] & 0xff) == 0x0d and not (t[0] & 0x5000):
            t = t[-1][1]
        return t

    def ops_um(ts, td, renomeado):
        ts = desempacota_composto(ts)
        td = desempacota_composto(td)
        ks = ts[0] & 0xff; fs = (ts[0] >> 8) & 0xff
        kd = td[0] & 0xff; fd = (td[0] >> 8) & 0xff

        if renomeado:
            # Adaptacao binaria direta sem mudanca nos bytes (2025+: int64 -> LongPair)
            if kd == 0x0e and (fd & 0x0f) == 0 and eb.classes[td[-1]].nome == "LongPair" and ks == 0x0b and not (fs & 0x50):
                return ([8], {})

        if ks == 0x08 and kd == 0x08 and (fs & 0x50) != 0x10 and (fd & 0x50) != 0x10:
            return ([(5,)], {})

        if (fs & 0x50) or (fd & 0x50):
            return None

        if ks == 0x0e and kd == 0x0e:
            subs = fs & 0x0f; subd = fd & 0x0f
            if subs == 0 and subd == 0:
                par_sub = (ts[-1], td[-1])
                if par_sub in em_curso:
                    return ([(16, ts[-1], td[-1])], {})
                return compilar_par(ts[-1], td[-1])
            if subs == 3 and subd == 3:
                return ([(9,)], {})
            if subs not in (0, 3) and subd not in (0, 3):
                return ([(8,)], {})
            return None

        if ks != 0x0e and kd != 0x0e:
            if ks == 0x08 and kd == 0x08:
                return ([(5,)], {})
            if ks == 0x08 or kd == 0x08:
                return None
            if kd == 0x0a and ks == 0x0a:
                return ([(7,)], {})
            if kd == 0x0a or ks == 0x0a:
                return None
            tams = _TAM_GET(ks); tamd = _TAM_GET(kd)
            if tams is None or tamd is None:
                return None
            if tams == tamd:
                return ([tamd], {})
            if tams == 8 and tamd == 4:
                return ([(3,)], {})
            if tams == 4 and tamd == 8:
                return None
        return None

    def ops_campo(cn, nm, ts, td, renomeado):
        if nm == "m_blob":
            return None
        ts = desempacota_composto(ts)
        td = desempacota_composto(td)
        fs = (ts[0] >> 8) & 0xff; fd = (td[0] >> 8) & 0xff
        ks = ts[0] & 0xff; kd = td[0] & 0xff

        # Caso especial renomeado: XYZ (objeto 24B) -> fixo[3] doubles (24B)
        if renomeado and kd == 0x07 and (fd & 0x50) == 0x10 and td[1] == 3 and ks == 0x0e and (fs & 0x5f) == 0:
            if ea.classes[ts[-1]].nome == "XYZ":
                return ([24], {})

        # Vetor fixo
        if (fs & 0x50) == 0x10 or (fd & 0x50) == 0x10:
            if (fs & 0x50) != 0x10 or (fd & 0x50) != 0x10 or ts[1] != td[1]:
                return None
            ts_elem = (ts[0] & ~0x5000,) + ts[2:]
            td_elem = (td[0] & ~0x5000,) + td[2:]
            sub = ops_campo("", "", ts_elem, td_elem, False)
            if sub is None:
                return None
            s_ops, s_av = sub
            av = {k: v * ts[1] for k, v in s_av.items()} if s_av else {}
            return (list(s_ops) * ts[1], av)

        # Vetor variavel (nao texto)
        if (fs & 0x40 and ks != 0x08) or (fd & 0x40 and kd != 0x08):
            if not (fs & 0x40 and ks != 0x08 and fd & 0x40 and kd != 0x08):
                return None
            if (cn, nm) == ("ElemTable", "m_elemArr"):
                ts_elem = desempacota_composto((ts[0] & ~0x5000,) + ts[1:])
                td_elem = desempacota_composto((td[0] & ~0x5000,) + td[1:])
                if (ts_elem[0] & 0xff) != 0x0e or ((ts_elem[0] >> 8) & 0x5f) != 0:
                    return None
                sub = ops_campo("", "", ts_elem, td_elem, False)
                if sub is None:
                    return None
                s_ops, s_av = sub
                s_comp = _compactar_trans_ops(s_ops)
                tam_src = 0
                for op_e in s_comp:
                    if type(op_e) is int:
                        tam_src += op_e
                    elif op_e[0] == 1:
                        tam_src += op_e[1]
                    elif op_e[0] == 2:
                        pass
                    elif op_e[0] == 3:
                        tam_src += 8
                    elif op_e[0] == 4:
                        tam_src += 8 * op_e[1]
                    else:
                        return None
                er_cls = ea.classes.get(ts_elem[-1])
                grav_er = [(fn, ft) for fn, ft in er_cls.campos if not objeto.nao_gravado(ft)] if er_cls and not er_cls.base else []
                if not grav_er or grav_er[0][0] != "m_id":
                    return None
                ident_cls = ea.por_nome.get("Identifier")
                larg_id = 8 if ident_cls is not None and "m_id64" in dict(ident_cls.campos) else 4
                return ([(17, tam_src, 0, larg_id, s_comp, tuple(s_av.items()))], {})
            if (cn, nm) in _VETORES_COM_REGRA or nm in _NOMES_VETOR_COM_REGRA:
                return None
            eh_parents = cn in regras.LISTAS_DE_IDS
            ts_elem = (ts[0] & ~0x5000,) + ts[1:]
            td_elem = (td[0] & ~0x5000,) + td[1:]
            sub = ops_campo("", "", ts_elem, td_elem, False)
            if sub is None:
                return None
            s_ops, s_av = sub
            s_comp = _compactar_trans_ops(s_ops)
            if len(s_comp) == 1 and not s_av:
                op0 = s_comp[0]
                if type(op0) is int:
                    if eh_parents and op0 == 4:
                        return ([(13, True)], {})
                    if not eh_parents:
                        return ([(10, op0)], {})
                elif type(op0) is tuple and op0[0] == 3:
                    return ([(12, eh_parents)], {})
            if eh_parents:
                return None
            return ([(14, s_comp, tuple(s_av.items()))], {})

        return ops_um(ts, td, renomeado)

    def compilar_reordenado(passos, campos_leitura, mapa_pos_leitura):
        """Campos em outra ordem no 2023 (o 2024 moveu muitos ...Id: GInfo, CurveElem, FamilyInstance...).
        Le cada campo da origem na ordem do arquivo para um buffer e grava os buffers na ordem do destino (op 18).
        So aceita campos sem ponteiro: a numeracao dos objetos donos segue a ordem de gravacao."""
        por_campo = [None] * len(campos_leitura)
        destino = []
        avisos = {}
        for cn, nm, t_dst, _, i_niv, pos_niv, renomeado, troca in passos:
            if troca:
                return None
            if i_niv is None:
                if (cn, nm) in regras.DERIVADOS_VALOR or (cn, nm) in regras.DERIVADOS:
                    return None
                k_av = "campo novo no destino: %s.%s" % (cn, nm)
                avisos[k_av] = avisos.get(k_av, 0) + 1
                destino.append(bytes_padrao(cn, nm, t_dst))
                continue
            if renomeado and (cn, nm) in regras.ADAPTA:
                return None
            j = mapa_pos_leitura[(i_niv, pos_niv)]
            fc = ops_campo(cn, nm, campos_leitura[j][2], t_dst, renomeado)
            if fc is None or not _sem_ponteiro(fc[0]):
                return None
            por_campo[j] = _compactar_trans_ops(fc[0])
            for k_av, v_av in fc[1].items():
                avisos[k_av] = avisos.get(k_av, 0) + v_av
            destino.append(j)
        leitura = []
        for j, (u_cls, u_nm, u_t) in enumerate(campos_leitura):
            if por_campo[j] is not None:
                leitura.append(por_campo[j])
                continue
            sk = skip_ops_valor(u_t)
            if sk is None:
                return None
            k_av = "campo descartado: %s.%s" % (u_cls, u_nm)
            avisos[k_av] = avisos.get(k_av, 0) + 1
            leitura.append(_compactar_trans_ops(sk))
        return ((18, tuple(leitura), tuple(destino)),), avisos

    def compilar_par(src_num, dst_num):
        chave = (src_num, dst_num)
        if chave in pares:
            return pares[chave]
        sc = ea.classes.get(src_num); dc = eb.classes.get(dst_num)
        if sc is None or dc is None:
            pares[chave] = None; return None
        if sc.nome != dc.nome and regras.CLASSES_TROCADAS.get(sc.nome) != dc.nome:
            pares[chave] = None; return None

        # Monta niveis na mesma convencao de Gravador.objeto (derivada -> bases)
        cadeia_src = []
        cur = sc
        while cur is not None:
            cadeia_src.append(cur)
            cur = ea.classes.get(cur.base) if cur.base else None

        # Ordem de leitura real no arquivo: base mais alta primeiro -> derivada por ultimo
        campos_leitura = []    # [(idx_nivel_em_niveis, pos_em_cs, nome_cls, nm, t_src)]
        niveis = []
        for idx_niv, cls_n in enumerate(cadeia_src):
            tem_base = bool(cls_n.base)
            gravados = [(nm, t) for nm, t in cls_n.campos if not objeto.nao_gravado(t)]
            nomes = tuple((["<base>"] if tem_base else []) + [nm for nm, _ in gravados])
            niveis.append((cls_n.nome, None, nomes))
        # Preenche campos_leitura da base para a derivada
        mapa_pos_leitura = {}
        for idx_niv in range(len(cadeia_src) - 1, -1, -1):
            cls_n = cadeia_src[idx_niv]
            offset = 1 if cls_n.base else 0
            gravados = [(nm, t) for nm, t in cls_n.campos if not objeto.nao_gravado(t)]
            for j, (nm, t) in enumerate(gravados):
                r_idx = len(campos_leitura)
                campos_leitura.append((cls_n.nome, nm, t))
                mapa_pos_leitura[(idx_niv, offset + j)] = r_idx

        passos, _ = g_ref._plano(dc, niveis)

        em_curso.add(chave)
        try:
            alvos = [mapa_pos_leitura[(ps[4], ps[5])] for ps in passos if ps[4] is not None]
            if any(b <= a for a, b in zip(alvos, alvos[1:])):
                # campos reordenados entre versoes: plano com buffers (sem ponteiros) ou AST
                res = compilar_reordenado(passos, campos_leitura, mapa_pos_leitura)
                pares[chave] = res
                return res
            ops = []
            avisos = {}
            prox_leitura = 0
            for cn, nm, t_dst, _, i_niv, pos_niv, renomeado, troca in passos:
                if troca:
                    pares[chave] = None; return None
                if i_niv is None:
                    if (cn, nm) in regras.DERIVADOS_VALOR or (cn, nm) in regras.DERIVADOS:
                        pares[chave] = None; return None
                    avisos["campo novo no destino: %s.%s" % (cn, nm)] = avisos.get(
                        "campo novo no destino: %s.%s" % (cn, nm), 0) + 1
                    ops.append((2, bytes_padrao(cn, nm, t_dst)))
                    continue
                if renomeado and (cn, nm) in regras.ADAPTA:
                    pares[chave] = None; return None
                alvo_r = mapa_pos_leitura[(i_niv, pos_niv)]
                while prox_leitura < alvo_r:
                    u_cls, u_nm, u_t = campos_leitura[prox_leitura]
                    sk = skip_ops_valor(u_t)
                    if sk is None:
                        pares[chave] = None; return None
                    ops.extend(sk)
                    k_av = "campo descartado: %s.%s" % (u_cls, u_nm)
                    avisos[k_av] = avisos.get(k_av, 0) + 1
                    prox_leitura += 1
                _, _, t_src = campos_leitura[alvo_r]
                prox_leitura = alvo_r + 1
                fc = ops_campo(cn, nm, t_src, t_dst, renomeado)
                if fc is None:
                    pares[chave] = None; return None
                f_ops, f_av = fc
                ops.extend(f_ops)
                for k_av, v_av in f_av.items():
                    avisos[k_av] = avisos.get(k_av, 0) + v_av

            while prox_leitura < len(campos_leitura):
                u_cls, u_nm, u_t = campos_leitura[prox_leitura]
                sk = skip_ops_valor(u_t)
                if sk is None:
                    pares[chave] = None; return None
                ops.extend(sk)
                k_av = "campo descartado: %s.%s" % (u_cls, u_nm)
                avisos[k_av] = avisos.get(k_av, 0) + 1
                prox_leitura += 1

            res = (_compactar_trans_ops(ops), avisos)
            pares[chave] = res
            return res
        finally:
            em_curso.discard(chave)

    # Planos de ponteiros: aceitam CLASSES_TROCADAS
    planos_ptr = {}
    # Planos de raiz: exigem nome exato em eb.por_nome (igual a Gravador._raiz)
    planos_raiz = {}
    for snum, sc in ea.classes.items():
        dc_ptr = eb.por_nome.get(regras.CLASSES_TROCADAS.get(sc.nome, sc.nome))
        if dc_ptr is not None:
            cp = compilar_par(snum, dc_ptr.num)
            if cp is not None:
                planos_ptr[snum] = (_PACK_H(dc_ptr.num), cp[0], tuple(cp[1].items()))
        dc_raiz = eb.por_nome.get(sc.nome)
        if dc_raiz is not None:
            cp_r = compilar_par(snum, dc_raiz.num)
            if cp_r is not None:
                planos_raiz[snum] = (_PACK_H(dc_raiz.num), cp_r[0], tuple(cp_r[1].items()))

    cached = (planos_raiz, planos_ptr, pares, mapa_0a)
    ea.__dict__[chave_cache] = cached
    return cached


def transcodificar_raiz(ea, eb, corpo, r=None, avisos_out=None, compilado=None):
    """Converte `corpo` (bytes de um registro de objeto) do catalogo `ea` para `eb`.
    Devolve `(bytes_convertidos, sem_classe, pos_lida)`. Usa transcodificacao binaria direta quando possivel
    e faz fallback automatico e identico para `Leitor + Gravador` quando alguma regra de AST se aplica."""
    if not objeto.RASTRO and len(corpo) >= 2:
        planos_raiz, planos_ptr, pares, mapa_0a = compilado or _compilar_transcodificador(ea, eb)
        snum0 = _U16(corpo, 0)[0]
        entrada0 = planos_raiz.get(snum0)
        if entrada0 is not None:
            try:
                out = bytearray(entrada0[0])
                out_ext = out.extend
                avisos_loc = {}
                if entrada0[2]:
                    for k_av, v_av in entrada0[2]:
                        avisos_loc[k_av] = avisos_loc.get(k_av, 0) + v_av
                fim = len(corpo)
                vistos = {1}
                vistos_add = vistos.add
                primeiro = None
                prox = 0
                max_ref_antes = 1
                fila = []
                fila_ap = fila.append
                removidos = r.removidos if (r is not None and r.removidos) else None

                def exec_ops(ops, p):
                    nonlocal primeiro, prox, max_ref_antes, out_ext
                    for op in ops:
                        if type(op) is int:
                            np = p + op
                            if np > fim:
                                raise objeto.Erro("fim dos dados")
                            out_ext(corpo[p:np])
                            p = np
                            continue
                        kd = op[0]
                        if kd == 3:
                            if p + 8 > fim:
                                raise objeto.Erro("fim dos dados em int64")
                            q = _I64(corpo, p)[0]; p += 8
                            if not -0x80000000 <= q <= 0xffffffff:
                                raise _FallbackAST()
                            out_ext(_PACK_U32(q & 0xffffffff))
                        elif kd == 4:
                            nb = 8 * op[1]
                            if p + nb > fim:
                                raise objeto.Erro("fim dos dados em multi-int64")
                            vals = op[2](corpo, p); p += nb
                            mn = min(vals); mx = max(vals)
                            if mn < -0x80000000 or mx > 0xffffffff:
                                raise _FallbackAST()
                            if mx <= 0x7fffffff:
                                out_ext(op[3](*vals))
                            else:
                                out_ext(struct.pack("<%dI" % op[1], *[v & 0xffffffff for v in vals]))
                        elif kd == 5:
                            if p + 4 > fim:
                                raise objeto.Erro("fim dos dados em texto")
                            cnt = _U32(corpo, p)[0]
                            nb = 4 + 2 * cnt
                            if cnt > fim - p or p + nb > fim:
                                raise objeto.Erro("texto cortado")
                            out_ext(corpo[p:p + nb])
                            p += nb
                        elif kd == 8:
                            if p + 4 > fim:
                                raise objeto.Erro("fim dos dados em ponteiro")
                            m = _U32(corpo, p)[0]; p += 4
                            if m == 0:
                                out_ext(b"\x00\x00\x00\x00")
                                continue
                            if m != 0xffffffff and m in vistos:
                                out_ext(_PACK_U32(m))
                                continue
                            if m != 0xffffffff:
                                if primeiro is None:
                                    if max_ref_antes >= m:
                                        raise _FallbackAST()
                                    primeiro = m
                                    prox = m + 1
                                else:
                                    if m != prox:
                                        raise _FallbackAST()
                                    prox += 1
                                vistos_add(m)
                            if p + 2 > fim:
                                raise objeto.Erro("fim dos dados na classe do ponteiro")
                            cnum = _U16(corpo, p)[0]; p += 2
                            ent = planos_ptr.get(cnum)
                            if ent is None:
                                raise _FallbackAST()
                            out_ext(_PACK_U32(m))
                            out_ext(ent[0])
                            fila_ap(ent)
                        elif kd == 9:
                            if p + 4 > fim:
                                raise objeto.Erro("fim dos dados em ref")
                            m = _U32(corpo, p)[0]; p += 4
                            if m == 0 or m == 0xffffffff:
                                out_ext(_PACK_U32(m))
                            elif primeiro is None:
                                if m > max_ref_antes:
                                    max_ref_antes = m
                                out_ext(_PACK_U32(m))
                            elif m < primeiro or m in vistos:
                                out_ext(_PACK_U32(m))
                            else:
                                raise _FallbackAST()
                        elif kd == 10:
                            if p + 4 > fim:
                                raise objeto.Erro("fim dos dados em vetor")
                            cnt = _U32(corpo, p)[0]
                            nb = 4 + cnt * op[1]
                            if cnt > fim - p or p + nb > fim:
                                raise objeto.Erro("vetor cortado")
                            out_ext(corpo[p:p + nb])
                            p += nb
                        elif kd == 12:
                            if p + 4 > fim:
                                raise objeto.Erro("fim dos dados em vetor id64")
                            cnt = _U32(corpo, p)[0]; p += 4
                            if cnt == 0:
                                out_ext(b"\x00\x00\x00\x00")
                                continue
                            nb = 8 * cnt
                            if cnt > fim - p or p + nb > fim:
                                raise objeto.Erro("vetor id64 cortado")
                            vals = struct.unpack_from("<%dq" % cnt, corpo, p); p += nb
                            if op[1] and removidos is not None:
                                vals = [v for v in vals if v not in removidos]
                                cnt = len(vals)
                                if cnt == 0:
                                    out_ext(b"\x00\x00\x00\x00")
                                    continue
                            mn = min(vals); mx = max(vals)
                            if mn < -0x80000000 or mx > 0xffffffff:
                                raise _FallbackAST()
                            out_ext(_PACK_U32(cnt))
                            if mx <= 0x7fffffff:
                                out_ext(struct.pack("<%di" % cnt, *vals))
                            else:
                                out_ext(struct.pack("<%dI" % cnt, *[v & 0xffffffff for v in vals]))
                        elif kd == 13:
                            if p + 4 > fim:
                                raise objeto.Erro("fim dos dados em vetor id32")
                            cnt = _U32(corpo, p)[0]
                            nb = 4 + 4 * cnt
                            if cnt > fim - p or p + nb > fim:
                                raise objeto.Erro("vetor id32 cortado")
                            if not (op[1] and removidos is not None):
                                out_ext(corpo[p:p + nb]); p += nb
                            else:
                                p += 4
                                if cnt == 0:
                                    out_ext(b"\x00\x00\x00\x00")
                                else:
                                    vals = [v for v in struct.unpack_from("<%di" % cnt, corpo, p) if v not in removidos]
                                    p += 4 * cnt
                                    out_ext(_PACK_U32(len(vals)))
                                    if vals:
                                        out_ext(struct.pack("<%di" % len(vals), *vals))
                        elif kd == 14:
                            if p + 4 > fim:
                                raise objeto.Erro("fim dos dados em vetor geral")
                            cnt = _U32(corpo, p)[0]; p += 4
                            if cnt > fim - p:
                                raise objeto.Erro("quantidade absurda em vetor")
                            out_ext(_PACK_U32(cnt))
                            if cnt:
                                if op[2]:
                                    for k_av, v_av in op[2]:
                                        avisos_loc[k_av] = avisos_loc.get(k_av, 0) + v_av * cnt
                                sub = op[1]
                                for _ in range(cnt):
                                    p = exec_ops(sub, p)
                        elif kd == 7:
                            if p + 2 > fim:
                                raise objeto.Erro("fim dos dados em numero de classe")
                            num_c = _U16(corpo, p)[0]; p += 2
                            if num_c == 0:
                                out_ext(b"\x00\x00")
                            else:
                                b2 = mapa_0a.get(num_c)
                                if b2 is None:
                                    raise _FallbackAST()
                                out_ext(b2)
                        elif kd == 1:
                            p += op[1]
                            if p > fim:
                                raise objeto.Erro("fim dos dados em skip")
                        elif kd == 2:
                            out_ext(op[1])
                        elif kd == 6:
                            if p + 4 > fim:
                                raise objeto.Erro("fim dos dados em skip texto")
                            cnt = _U32(corpo, p)[0]; p += 4 + 2 * cnt
                            if p > fim:
                                raise objeto.Erro("skip texto cortado")
                        elif kd == 11:
                            if p + 4 > fim:
                                raise objeto.Erro("fim dos dados em skip vetor")
                            cnt = _U32(corpo, p)[0]; p += 4 + cnt * op[1]
                            if p > fim:
                                raise objeto.Erro("skip vetor cortado")
                        elif kd == 15:
                            if p + 4 > fim:
                                raise objeto.Erro("fim dos dados em skip vetor geral")
                            cnt = _U32(corpo, p)[0]; p += 4
                            if cnt > fim - p:
                                raise objeto.Erro("skip vetor absurdo")
                            for _ in range(cnt):
                                p = exec_ops(op[1], p)
                        elif kd == 16:
                            cp_rec = pares.get((op[1], op[2]))
                            if cp_rec is None:
                                raise _FallbackAST()
                            for k_av, v_av in cp_rec[1].items():
                                avisos_loc[k_av] = avisos_loc.get(k_av, 0) + v_av
                            p = exec_ops(cp_rec[0], p)
                        elif kd == 18:
                            # campos reordenados: le na ordem da origem, um buffer por campo, grava na ordem do 2023
                            salvo = out_ext
                            partes = []
                            try:
                                for f_ops in op[1]:
                                    buf = bytearray()
                                    out_ext = buf.extend
                                    p = exec_ops(f_ops, p)
                                    partes.append(buf)
                            finally:
                                out_ext = salvo
                            for item in op[2]:
                                out_ext(partes[item] if type(item) is int else item)
                        elif kd == 17:
                            if p + 4 > fim:
                                raise objeto.Erro("fim dos dados em ElemTable")
                            cnt = _U32(corpo, p)[0]; p += 4
                            tam_er, off_id, larg_id, sub_er, av_er = op[1], op[2], op[3], op[4], op[5]
                            if cnt > fim - p or p + cnt * tam_er > fim:
                                raise objeto.Erro("ElemTable cortada")
                            if removidos is None:
                                if r is not None:
                                    r.n_elementos = cnt
                                out_ext(_PACK_U32(cnt))
                                if cnt:
                                    if av_er:
                                        for k_av, v_av in av_er:
                                            avisos_loc[k_av] = avisos_loc.get(k_av, 0) + v_av * cnt
                                    for _ in range(cnt):
                                        p = exec_ops(sub_er, p)
                            else:
                                pos_cnt = len(out)
                                out_ext(b"\x00\x00\x00\x00")
                                le_id = _I64 if larg_id == 8 else _I32
                                kept = 0
                                for _ in range(cnt):
                                    if le_id(corpo, p + off_id)[0] in removidos:
                                        p += tam_er
                                    else:
                                        kept += 1
                                        p = exec_ops(sub_er, p)
                                if kept and av_er:
                                    for k_av, v_av in av_er:
                                        avisos_loc[k_av] = avisos_loc.get(k_av, 0) + v_av * kept
                                out[pos_cnt:pos_cnt + 4] = _PACK_U32(kept)
                                if r is not None:
                                    r.n_elementos = kept
                    return p

                p = exec_ops(entrada0[1], 2)
                qi = 0
                while qi < len(fila):
                    ent = fila[qi]; qi += 1
                    if ent[2]:
                        for k_av, v_av in ent[2]:
                            avisos_loc[k_av] = avisos_loc.get(k_av, 0) + v_av
                    p = exec_ops(ent[1], p)

                if avisos_out is not None and avisos_loc:
                    for k_av, v_av in avisos_loc.items():
                        avisos_out[k_av] = avisos_out.get(k_av, 0) + v_av
                return bytes(out), False, p
            except _FallbackAST:
                pass

    L = objeto.Leitor(ea, corpo, adiado=True)
    arv = L.raiz()
    g = Gravador(ea, eb, r)
    novo = g.raiz(arv, L.menor_m) + L.cauda
    if avisos_out is not None and g.avisos:
        for k_av, v_av in g.avisos.items():
            avisos_out[k_av] = avisos_out.get(k_av, 0) + v_av
    return novo, g.sem_classe, L.p


def transcodificar_corpo(ea, eb, corpo, r=None, avisos_out=None, compilado=None):
    """Converte `corpo` (bytes de um registro de objeto) do catalogo `ea` para `eb`.
    Devolve `(bytes_convertidos, sem_classe)`."""
    novo, sem_classe, _ = transcodificar_raiz(ea, eb, corpo, r, avisos_out, compilado)
    return novo, sem_classe
