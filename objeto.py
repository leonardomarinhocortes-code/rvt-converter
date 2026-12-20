# -*- coding: utf-8 -*-
"""Leitor generico dos objetos do Revit, guiado pelo catalogo de classes (esquema.py)."""
import struct

TAM = {0x01: 1, 0x02: 1, 0x03: 2, 0x04: 4, 0x05: 4, 0x06: 4, 0x07: 8, 0x09: 16, 0x0a: 2, 0x0b: 8}
_TAM_GET = TAM.get
_U16 = struct.Struct("<H").unpack_from
_U32 = struct.Struct("<I").unpack_from
_I32 = struct.Struct("<i").unpack_from
_I64 = struct.Struct("<q").unpack_from


class Erro(Exception):
    pass


# Rastro (posicao, caminho do campo) de cada campo lido/gravado: so para depuracao (scripts de estudo ligam com
# objeto.RASTRO = True). Desligado, a conversao nao concatena caminhos de texto em cada campo.
RASTRO = False


# ---- armazenamento extensivel (Extensible Storage)
ES_ESQUEMAS = {}
ES_TAM = {"int": 4, "unsigned int": 4, "short": 2, "unsigned short": 2, "float": 4, "double": 8, "bool": 1,
          "char": 1, "unsigned char": 1, "GUIDvalue": 16, "XYZ": 24, "UV": 16}
ES_TEXTO = {"TCHAR", "AStringWrapper", "AString"}
ES_ID = {"ElementId"}


def nao_gravado(t):
    """Campo listado no catalogo mas que nao vai para o arquivo (2027+: bit 0x02 no 3o byte do tipo)."""
    return bool((t[0] >> 16) & 0x02)


def _divide_par(s):
    """'A, B' -> ('A', 'B'), respeitando < > aninhados."""
    nivel = 0
    for i, ch in enumerate(s):
        if ch == "<":
            nivel += 1
        elif ch == ">":
            nivel -= 1
        elif ch == "," and nivel == 0:
            return s[:i].strip(), s[i + 1:].strip()
    raise Erro("tipo de par do armazenamento extensivel nao entendido: %r" % s)


def _acha(no, num, out, pular=()):
    t = type(no)
    if t is tuple:
        if len(no) == 3 and no[0] == "obj":
            n_cls = no[1]
            if n_cls == num:
                out.append(no)
                return
            if n_cls in pular:
                return
            for _, v in no[2]:
                if type(v) in (tuple, list):
                    _acha(v, num, out, pular)
        elif no and no[0] in ("vet", "fixo"):
            lst = no[1]
            if lst and type(lst[0]) in (tuple, list):
                if type(lst[0]) is tuple and len(lst[0]) == 3 and lst[0][0] == "obj" and lst[0][1] in pular:
                    return
                for v in lst:
                    if type(v) in (tuple, list):
                        _acha(v, num, out, pular)
        else:
            for v in no:
                if type(v) in (tuple, list):
                    _acha(v, num, out, pular)
    elif t is list:
        for v in no:
            if type(v) in (tuple, list):
                _acha(v, num, out, pular)


def esquemas_es(esq, arvore):
    """{guid: [(tipo, recipiente)]} dos ESSchema encontrados numa arvore lida (ex.: Global/Latest)."""
    if "ESSchema" not in esq.por_nome:
        return {}
    pular = {esq.por_nome[nm].num for nm in ("ElemRec", "ElementId", "Identifier", "GUIDvalue", "XYZ", "UV")
             if nm in esq.por_nome}
    achados = []
    # Atalho para ADocument: ESSchema fica dentro de m_schemaStorage
    sub_arv = arvore
    if type(arvore) is tuple and len(arvore) == 3 and arvore[0] == "raiz" and type(arvore[2]) is tuple:
        d_top = dict(arvore[2][2])
        if "m_schemaStorage" in d_top:
            sub_arv = d_top["m_schemaStorage"]
    _acha(sub_arv, esq.por_nome["ESSchema"].num, achados, pular)
    res = {}
    for sch in achados:
        c = dict(sch[2])
        g = []
        _acha(c["m_guid"], esq.por_nome["GUIDvalue"].num, g)
        guid = dict(g[0][2])["m_guid"] if g else None
        campos = []
        for fl in c["m_fields"][1]:
            d = dict(fl[2])
            campos.append((inteiro_de(d["m_entryIndex"]), d["m_fieldTypeName"][1].decode("utf-16-le"),
                           inteiro_de(d["m_containerType"])))
        if guid:
            res[guid] = [(t, r) for _, t, r in sorted(campos)]
    return res


class Leitor(object):
    def __init__(self, esq, x, adiado=False):
        self.e = esq
        self.x = x
        self.n = len(x)
        self.p = 0
        self.adiado = adiado
        self.fila = []
        self.vistos = {1}
        self.menor_m = None
        self.rastro = [] if RASTRO else None
        self.lidos = esq.__dict__.setdefault("_campos_lidos_v2", {})
        self.es = False
        self.cauda = b""
        self.es_esq = ES_ESQUEMAS

    def u16(self):
        p = self.p
        if p + 2 > self.n:
            raise Erro("fim dos dados em u16 (pos %d)" % p)
        self.p = p + 2
        return _U16(self.x, p)[0]

    def u32(self):
        p = self.p
        if p + 4 > self.n:
            raise Erro("fim dos dados em u32 (pos %d)" % p)
        self.p = p + 4
        return _U32(self.x, p)[0]

    def conta(self, onde=""):
        n = self.u32()
        if n > self.n - self.p:
            raise Erro("quantidade %d absurda em %s (pos %d)" % (n, onde, self.p - 4))
        return n

    # ---- valores
    def simples(self, k, onde=""):
        if k == 0x08:
            n = self.conta(onde)
            p = self.p
            fim = p + 2 * n
            if fim > self.n:
                raise Erro("texto cortado em %s" % onde)
            s = self.x[p:fim]
            self.p = fim
            return ("s", s)
        tam = _TAM_GET(k)
        if tam is None:
            raise Erro("tipo simples %02x em %s (pos %d)" % (k, onde, self.p))
        p = self.p
        fim = p + tam
        if fim > self.n:
            raise Erro("fim dos dados em %s" % onde)
        v = self.x[p:fim]
        self.p = fim
        return v

    def um(self, t, onde="", eh_blob=False):
        cod = t[0]; k = cod & 0xff; f = (cod >> 8) & 0xff
        if k == 0x0d:
            nm, interno = t[-1]
            return self.valor(interno, (onde + "/" + nm) if RASTRO else "", nm == "m_blob")
        if k == 0x0e:
            sub = f & 0x0f
            if sub == 0:
                return self.objeto(t[-1], onde)
            if sub == 3:
                return ("ref", self.u32())
            return self.ponteiro(onde, eh_blob)
        return self.simples(k, onde)

    def valor(self, t, onde="", eh_blob=False):
        cod = t[0]
        if not cod & 0x5000:
            tam = _TAM_GET(cod & 0xff)
            if tam is not None:
                p = self.p
                fim = p + tam
                if fim > self.n:
                    raise Erro("fim dos dados em %s" % onde)
                v = self.x[p:fim]
                self.p = fim
                return v
        f = (cod >> 8) & 0xff
        if (f & 0x50) == 0x10:
            return ("fixo", [self.um(t, onde) for _ in range(t[1])])
        if f & 0x40 and (cod & 0xff) != 0x08:
            n = self.conta(onde)
            oi = (onde + "[]") if RASTRO else ""
            return ("vet", [self.um(t, oi) for _ in range(n)])
        return self.um(t, onde, eh_blob)

    def ponteiro(self, onde="", eh_blob=False):
        m = self.u32()
        if m == 0:
            return ("nulo",)
        if m != 0xffffffff:
            if m in self.vistos:
                return ("ja", m)
            self.vistos.add(m)
            if self.menor_m is None or m < self.menor_m:
                self.menor_m = m
        num = self.u16()
        eh_b = eh_blob or (RASTRO and onde.endswith(".m_blob"))
        guid_conhecido = (m == 0xffffffff and eh_b and self.adiado
                          and self.p + 14 <= self.n and self.x[self.p - 2:self.p + 14] in self.es_esq)
        if guid_conhecido or (num not in self.e.classes and m == 0xffffffff and eh_b):
            self.p -= 2
            if self.p + 16 > self.n:
                raise Erro("GUID ES cortado em %s" % onde)
            g = self.x[self.p:self.p + 16]; self.p += 16
            if g in self.es_esq and self.adiado:
                alvo = ["es", g, None]
                self.fila.append((alvo, onde))
                return alvo
            self.es = True
            return ("es", g)
        if num not in self.e.classes:
            raise Erro("ponteiro %x para classe %d inexistente em %s (pos %d)" % (m, num, onde, self.p - 2))
        if self.adiado:
            alvo = ["novo", m, num, None]
            self.fila.append((alvo, onde))
            return alvo
        return ["novo", m, num, self.objeto(num, onde)]

    def objeto(self, num, onde=""):
        c = self.e.classes.get(num)
        if c is None:
            raise Erro("classe %d inexistente em %s" % (num, onde))
        campos = []
        if c.base:
            campos.append(("<base>", self.objeto(c.base, onde)))
        lidos = self.lidos.get(num)
        if lidos is None:
            lidos = self.lidos[num] = [(nm, t, "." + nm, nm == "m_blob") for nm, t in c.campos if not nao_gravado(t)]
        rastro = self.rastro
        if rastro is None:
            valor = self.valor
            ap = campos.append
            for nm, t, _, eh_blob in lidos:
                ap((nm, valor(t, "", eh_blob)))
        else:
            for nm, t, ponto, eh_blob in lidos:
                o = onde + ponto
                rastro.append((self.p, o))
                campos.append((nm, self.valor(t, o, eh_blob)))
        return ("obj", num, campos)

    def corpo_es(self, guid, onde=""):
        pedacos = []
        ident = self.e.por_nome.get("Identifier")
        largura_id = 8 if ident is not None and "m_id64" in dict(ident.campos) else 4

        def um(tipo):
            tipo = tipo.strip()
            if tipo.startswith("std::pair<") and tipo.endswith(">"):
                chave, val = _divide_par(tipo[len("std::pair<"):-1])
                um(chave); um(val)
            elif tipo in ES_TAM:
                tam = ES_TAM[tipo]
                if self.p + tam > self.n:
                    raise Erro("armazenamento extensivel cortado em %s" % onde)
                pedacos.append(("b", self.x[self.p:self.p + tam])); self.p += tam
            elif tipo in ES_TEXTO:
                cnt = self.conta(onde)
                if self.p + 2 * cnt > self.n:
                    raise Erro("texto ES cortado em %s" % onde)
                pedacos.append(("b", self.x[self.p - 4:self.p + 2 * cnt])); self.p += 2 * cnt
            elif tipo in ES_ID:
                if self.p + largura_id > self.n:
                    raise Erro("id ES cortado em %s" % onde)
                pedacos.append(("id", self.x[self.p:self.p + largura_id])); self.p += largura_id
            else:
                raise Erro("armazenamento extensivel: tipo de campo %r ainda nao suportado em %s" % (tipo, onde))

        for tipo, recip in self.es_esq[guid]:
            if recip == 0:
                um(tipo)
            elif recip in (1, 2):
                cnt = self.conta(onde)
                pedacos.append(("b", self.x[self.p - 4:self.p]))
                for _ in range(cnt):
                    um(tipo)
            else:
                raise Erro("armazenamento extensivel: recipiente %d ainda nao suportado em %s" % (recip, onde))
        if self.p > self.n:
            raise Erro("armazenamento extensivel passou do fim em %s" % onde)
        return pedacos

    def raiz(self):
        num = self.u16()
        if num not in self.e.classes:
            raise Erro("classe raiz %d inexistente" % num)
        r = self.objeto(num, self.e.classes[num].nome if RASTRO else "")
        fila = self.fila
        qi = 0
        while qi < len(fila):
            alvo, onde = fila[qi]
            qi += 1
            o2 = (onde + "->") if RASTRO else ""
            if alvo[0] == "es":
                alvo[2] = self.corpo_es(alvo[1], o2)
            else:
                alvo[3] = self.objeto(alvo[2], o2)
        if self.es:
            self.cauda = self.x[self.p:]; self.p = self.n
        return ("raiz", num, r)


# ---------------------------------------------------------------- validador estrutural compilado (sem alocar AST)
# Opcodes de validacao:
#   int > 0           -> avanca N bytes fixos
#   (1,)              -> texto UTF-16 (u32 n + 2*n bytes)
#   (2, eh_blob)      -> ponteiro (u32 m [+ u16 classe / GUID ES])
#   (3, tam_item)     -> vetor variavel de itens de tamanho fixo tam_item
#   (4, sub_ops)      -> vetor variavel de itens gerais
#   (5, qtd, sub_ops) -> vetor fixo de itens gerais

def _compactar_val_ops(ops):
    out = []
    acc = 0
    for op in ops:
        if type(op) is int:
            acc += op
        else:
            if acc:
                out.append(acc)
                acc = 0
            out.append(op)
    if acc:
        out.append(acc)
    return tuple(out)


def _compilar_validador(esq):
    cache = esq.__dict__.get("_val_planos")
    if cache is not None:
        return cache
    planos = {}
    em_curso = set()
    classes = esq.classes

    def ops_um(t, eh_blob):
        cod = t[0]; k = cod & 0xff; f = (cod >> 8) & 0xff
        if k == 0x0d:
            nm, interno = t[-1]
            return ops_valor(interno, nm == "m_blob")
        if k == 0x0e:
            sub = f & 0x0f
            if sub == 0:
                alvo = t[-1]
                if alvo in em_curso:
                    return ((6, alvo),)
                return ops_classe(alvo)
            if sub == 3:
                return (4,)
            return ((2, eh_blob),)
        if k == 0x08:
            return ((1,),)
        tam = _TAM_GET(k)
        if tam is None:
            raise Erro("tipo simples %02x desconhecido no catalogo" % k)
        return (tam,)

    def ops_valor(t, eh_blob):
        cod = t[0]; f = (cod >> 8) & 0xff
        if (f & 0x50) == 0x10:
            sub = _compactar_val_ops(ops_um(t, False))
            qtd = t[1]
            if len(sub) == 1 and type(sub[0]) is int:
                return (qtd * sub[0],)
            return ((5, qtd, sub),)
        if f & 0x40 and (cod & 0xff) != 0x08:
            sub = _compactar_val_ops(ops_um(t, False))
            if len(sub) == 1 and type(sub[0]) is int:
                return ((3, sub[0]),)
            return ((4, sub),)
        return ops_um(t, eh_blob)

    def ops_classe(num):
        res = planos.get(num)
        if res is not None:
            return res
        c = classes.get(num)
        if c is None:
            raise Erro("classe %d inexistente no catalogo" % num)
        em_curso.add(num)
        try:
            bruto = []
            if c.base:
                bruto.extend(ops_classe(c.base))
            for nm, t in c.campos:
                if not nao_gravado(t):
                    bruto.extend(ops_valor(t, nm == "m_blob"))
            res = planos[num] = _compactar_val_ops(bruto)
            return res
        finally:
            em_curso.discard(num)

    for num in classes:
        ops_classe(num)
    ident = esq.por_nome.get("Identifier")
    largura_id = 8 if ident is not None and "m_id64" in dict(ident.campos) else 4
    cache = esq.__dict__["_val_planos"] = (planos, largura_id)
    return cache


def _val_es_item(tipo, x, p, fim, largura_id):
    tipo = tipo.strip()
    if tipo.startswith("std::pair<") and tipo.endswith(">"):
        c1, c2 = _divide_par(tipo[len("std::pair<"):-1])
        p = _val_es_item(c1, x, p, fim, largura_id)
        return _val_es_item(c2, x, p, fim, largura_id)
    if tipo in ES_TAM:
        p += ES_TAM[tipo]
        if p > fim:
            raise Erro("ES cortado")
        return p
    if tipo in ES_TEXTO:
        if p + 4 > fim:
            raise Erro("ES texto sem tamanho")
        cnt = _U32(x, p)[0]; p += 4
        if cnt > fim - p or p + 2 * cnt > fim:
            raise Erro("ES texto cortado")
        return p + 2 * cnt
    if tipo in ES_ID:
        p += largura_id
        if p > fim:
            raise Erro("ES id cortado")
        return p
    raise Erro("ES tipo nao suportado: %r" % tipo)


def _val_es(guid, x, p, fim, largura_id, es_esq):
    for tipo, recip in es_esq[guid]:
        if recip == 0:
            p = _val_es_item(tipo, x, p, fim, largura_id)
        elif recip in (1, 2):
            if p + 4 > fim:
                raise Erro("ES lista sem tamanho")
            cnt = _U32(x, p)[0]; p += 4
            if cnt > fim - p:
                raise Erro("ES lista absurda")
            for _ in range(cnt):
                p = _val_es_item(tipo, x, p, fim, largura_id)
        else:
            raise Erro("ES recipiente %d nao suportado" % recip)
    return p


def validar_raiz(esq, x):
    """Valida a estrutura binaria completa de um objeto serializado sem alocar a arvore Python.
    Devolve a posicao final lida (igual a Leitor.p); levanta objeto.Erro se houver qualquer inconsistencia."""
    planos, largura_id = _compilar_validador(esq)
    fim = len(x)
    if fim < 2:
        raise Erro("registro vazio ou menor que 2 bytes")
    num = _U16(x, 0)[0]
    plano0 = planos.get(num)
    if plano0 is None:
        raise Erro("classe raiz %d inexistente" % num)
    vistos = {1}
    vistos_add = vistos.add
    fila = []
    fila_ap = fila.append
    es_esq = ES_ESQUEMAS
    tem_es_cauda = False

    def exec_ops(ops, p):
        nonlocal tem_es_cauda
        for op in ops:
            if type(op) is int:
                p += op
                if p > fim:
                    raise Erro("fim dos dados (pos %d > %d)" % (p, fim))
                continue
            kd = op[0]
            if kd == 1:
                if p + 4 > fim:
                    raise Erro("fim dos dados em texto")
                cnt = _U32(x, p)[0]; p += 4
                if cnt > fim - p or p + 2 * cnt > fim:
                    raise Erro("texto cortado (%d chars)" % cnt)
                p += 2 * cnt
            elif kd == 2:
                if p + 4 > fim:
                    raise Erro("fim dos dados em ponteiro")
                m = _U32(x, p)[0]; p += 4
                if m == 0:
                    continue
                if m != 0xffffffff:
                    if m in vistos:
                        continue
                    vistos_add(m)
                if p + 2 > fim:
                    raise Erro("fim dos dados na classe do ponteiro")
                cnum = _U16(x, p)[0]; p += 2
                if m == 0xffffffff and op[1]:
                    if (p + 14 <= fim and x[p - 2:p + 14] in es_esq) or cnum not in planos:
                        if p + 14 > fim:
                            raise Erro("GUID ES cortado")
                        g = x[p - 2:p + 14]; p += 14
                        if g in es_esq:
                            fila_ap((0, g))
                        else:
                            tem_es_cauda = True
                        continue
                if cnum not in planos:
                    raise Erro("ponteiro %x para classe %d inexistente" % (m, cnum))
                fila_ap((cnum, None))
            elif kd == 3:
                if p + 4 > fim:
                    raise Erro("fim dos dados em vetor")
                cnt = _U32(x, p)[0]; p += 4
                nb = cnt * op[1]
                if cnt > fim - p or p + nb > fim:
                    raise Erro("vetor cortado (%d itens)" % cnt)
                p += nb
            elif kd == 4:
                if p + 4 > fim:
                    raise Erro("fim dos dados em vetor")
                cnt = _U32(x, p)[0]; p += 4
                if cnt > fim - p:
                    raise Erro("quantidade %d absurda em vetor" % cnt)
                sub = op[1]
                for _ in range(cnt):
                    p = exec_ops(sub, p)
            elif kd == 5:
                sub = op[2]
                for _ in range(op[1]):
                    p = exec_ops(sub, p)
            else:
                p = exec_ops(planos[op[1]], p)
        return p

    p = exec_ops(plano0, 2)
    qi = 0
    while qi < len(fila):
        cnum, guid = fila[qi]
        qi += 1
        if guid is not None:
            p = _val_es(guid, x, p, fim, largura_id, es_esq)
        else:
            p = exec_ops(planos[cnum], p)
    if tem_es_cauda:
        p = fim
    return p


def inteiro_de(v):
    """Inteiro com sinal de um campo simples de 4 ou 8 bytes."""
    return (_I64(v, 0) if len(v) == 8 else _I32(v, 0))[0]
