# -*- coding: utf-8 -*-
"""Regrava uma arvore de objetos lida num catalogo (origem) no formato de outro catalogo (destino)."""
import struct
import objeto
import regras

TAM = objeto.TAM
_TAM_GET = TAM.get
_U16 = struct.Struct("<H").unpack_from
_I32 = struct.Struct("<i").unpack_from
_I64 = struct.Struct("<q").unpack_from
_PACK_H = struct.Struct("<H").pack
_PACK_I = struct.Struct("<i").pack
_PACK_U32 = struct.Struct("<I").pack
_PACK_Q = struct.Struct("<q").pack
_PLANOS = {}    # (id(e_src), id(e_dst), classe de destino, classes e campos dos niveis da origem) -> casamento
_POS_BASE = {}  # nomes dos campos de um nivel -> posicao do <base> (-1: nao tem)
_NAO_DADO = object()

# (classe, campo no destino) -> campo na origem
RENOMEADOS = {}


class Gravador(object):
    def __init__(self, e_src, e_dst, regras=None):
        self.r = regras
        self.cls_atual = self.campo_atual = None
        self.s = e_src
        self.d = e_dst
        self.out = bytearray()
        self.fila = []
        # numeracao dos objetos: o Revit numera em sequencia, na ordem da primeira mencao no registro (o objeto ou
        # uma referencia anterior a ele). Quando um objeto numerado sai (classe ou campo sem equivalente), os
        # seguintes sao renumerados e as referencias acompanham; com buraco, "can't get loaded object with Tag=n"
        self.ids = {}           # numero na origem -> numero gravado
        self.prox = None
        self.primeiro = None    # menor numero da origem (os abaixo dele sao implicitos: 1 = documento, 2 = elemento)
        self.declarados = set()  # numeros da origem gravados como objeto
        self.fantasmas = set()   # numeros referenciados que nao sao gravados (2a passada: viram nulo)
        self.avisos = {}
        self.rastro = [] if objeto.RASTRO else None
        self.sem_classe = False
        self.descartados = set()      # numeros de objetos de classe sem equivalente (as referencias viram nulo)
        self._rapido_1niv = e_src.__dict__.setdefault(("_grav_1niv", id(e_dst)), {})

    def aviso(self, chave):
        self.avisos[chave] = self.avisos.get(chave, 0) + 1

    def w32(self, v):
        self.out += _PACK_U32(v & 0xffffffff)

    # ---- valores
    def padrao(self, t, onde):
        cod = t[0]; k = cod & 0xff; f = (cod >> 8) & 0xff
        if (f & 0x50) == 0x10:
            for _ in range(t[1]):
                self.padrao_um(t, onde)
        elif f & 0x40:
            self.w32(0)                       # vetor ou texto vazio
        else:
            self.padrao_um(t, onde)

    def padrao_um(self, t, onde):
        cod = t[0]; k = cod & 0xff; f = (cod >> 8) & 0xff
        if k == 0x0d:
            self.padrao(t[-1][1], onde)
        elif k == 0x0e:
            if f & 0x0f == 0:
                self.objeto(None, t[-1], onde)
            else:
                self.w32(0)
        elif k == 0x08:
            self.w32(0)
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
        if k == 0x0a:                         # numero de classe: troca pelo do catalogo de destino
            num = _U16(v, 0)[0]
            alvo = self.d.por_nome.get(self.s.classes[num].nome) if num in self.s.classes else None
            if num and alvo is None:
                self.aviso("classe sem equivalente (numero): %s" % (self.s.classes[num].nome if num in self.s.classes else num))
                self.sem_classe = True
            self.out += _PACK_H(alvo.num if alvo else 0)
        elif n == len(v):
            self.out += v
        elif n == 4 and len(v) == 8:          # int64 -> int
            q = _I64(v, 0)[0]
            if not -0x80000000 <= q <= 0xffffffff:
                self.aviso("id nao cabe em 32 bits: %s" % onde)
            self.out += _PACK_U32(q & 0xffffffff)
        elif n == 8 and len(v) == 4:
            self.out += _PACK_Q(_I32(v, 0)[0])
        else:
            self.aviso("tamanho %d -> %s em %s" % (len(v), n, onde)); self.out += b"\0" * (n or 0)

    def um(self, v, t, onde):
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

    def valor(self, v, t, onde):
        cod = t[0]
        if type(v) is bytes and not cod & 0x5000:
            # atalho do caso mais comum: valor simples ja do tamanho certo (mesmo resultado de um -> simples)
            k = cod & 0xff
            if k != 0x0a and _TAM_GET(k) == len(v):
                self.out += v; return
        if isinstance(v, tuple) and v and v[0] == "raw":      # bytes ja no formato do destino (ver adapta)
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
            # objeto de classe que o destino nao tem: sai da lista (um ponteiro nulo no meio dela o Revit nao aceita)
            fica = []
            for it in itens:
                if isinstance(it, list) and it and it[0] == "novo" and self.sem_destino(it[2]):
                    self.aviso("item de classe sem equivalente tirado da lista: %s" % self.s.classes[it[2]].nome)
                    if it[1] != 0xffffffff:
                        self.descartados.add(it[1])
                    continue
                if isinstance(it, tuple) and it and it[0] == "ja" and it[1] in self.descartados:
                    continue
                fica.append(it)
            itens = fica
            self.w32(len(itens))
            for i, it in enumerate(itens):
                self.um(it, t, onde)
        else:
            self.um(v, t, onde)

    def ponteiro(self, v, onde):
        if v is None or v[0] == "nulo":
            self.w32(0); return
        if v[0] == "ja":
            if v[1] in self.descartados:
                self.w32(0)
            else:
                self.w_ref(v[1])
            return
        if v[0] == "novo_dst":
            alvo = self.d.por_nome[v[1]]
            self.w32(0xffffffff); self.out += struct.pack("<H", alvo.num)
            self.fila.append((None, alvo.num, onde + "->")); return
        if v[0] == "es":
            self.w32(0xffffffff); self.out += v[1]
            if len(v) > 2 and v[2] is not None:      # conteudo lido pelo esquema: vai na fila
                self.fila.append((("es", v[2]), None, onde + "->"))
            return
        if v[0] != "novo":
            self.aviso("ponteiro com %s em %s" % (v[0], onde)); self.w32(0); return
        _, m, num, corpo = v
        nome = self.s.classes[num].nome
        alvo = self.d.por_nome.get(regras.CLASSES_TROCADAS.get(nome, nome))
        if alvo is None:
            self.aviso("classe sem equivalente: %s" % nome)
            if m != 0xffffffff:
                self.descartados.add(m)
            self.w32(0); return
        self.w32(self.numera(m))
        self.out += struct.pack("<H", alvo.num)
        self.fila.append((corpo, alvo.num, onde + "->"))

    def _proximo(self):
        if self.prox is None:
            self.prox = self.primeiro
        novo = self.prox; self.prox += 1
        return novo

    def numera(self, m):
        """Numero gravado para um objeto numerado da origem: o Revit numera na ordem da primeira mencao
        (o proprio objeto ou uma referencia a ele que venha antes)."""
        if m == 0xffffffff:
            return m
        self.declarados.add(m)
        if m not in self.ids:
            self.ids[m] = self._proximo()
        return self.ids[m]

    def w_ref(self, m):
        if m == 0 or m == 0xffffffff or self.primeiro is None or m < self.primeiro:
            self.w32(m); return                      # 1 = documento, 2 = o proprio elemento
        if m not in self.ids:
            if m in self.fantasmas:                  # objeto que nao vai para o destino
                self.aviso("referencia a objeto que saiu"); self.w32(0); return
            self.ids[m] = self._proximo()            # referencia antes do objeto: ja ganha o numero
        self.w32(self.ids[m])

    def sem_destino(self, num):
        nome = self.s.classes[num].nome
        return self.d.por_nome.get(regras.CLASSES_TROCADAS.get(nome, nome)) is None

    def objeto(self, v, num, onde=""):
        c = self.d.classes[num]
        if v and v[0] == "int":
            # inteiro posto por regra onde o destino tem um objeto de um campo so (ex.: ElementId)
            if c.base or len(c.campos) != 1:
                self.aviso("inteiro em classe %s" % c.nome); v = None
            else:
                self.valor(v, c.campos[0][1], onde); return
        if self.rastro is None and type(v) is tuple and len(v) == 3 and v[0] == "obj":
            p1 = self._rapido_1niv.get((num, v[1])); cs0 = v[2]
            if p1 is not None and len(cs0) == p1[0]:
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
        niveis = []             # (classe da origem, [(campo, valor)], nomes dos campos)
        b = v
        while isinstance(b, tuple) and b and b[0] == "obj":
            cs = b[2]
            nomes = tuple([n for n, _ in cs])
            niveis.append((self.s.classes[b[1]].nome, cs, nomes))
            pb = _POS_BASE.get(nomes, -2)
            if pb == -2:
                pb = _POS_BASE[nomes] = (len(nomes) - 1 - nomes[::-1].index("<base>")) if "<base>" in nomes else -1
            b = cs[pb][1] if pb >= 0 else None
        if v and niveis and niveis[0][0] != c.nome and regras.CLASSES_TROCADAS.get(niveis[0][0]) != c.nome:
            self.aviso("classe %s gravada como %s" % (niveis[0][0], c.nome))
        # O casamento dos campos so depende dos catalogos, das classes e dos nomes dos campos
        chave = (id(self.s), id(self.d), num, tuple([(n, ns) for n, _, ns in niveis]))
        plano = _PLANOS.get(chave)
        if plano is None:
            plano = _PLANOS[chave] = self._plano(c, niveis)
        passos, descartados = plano
        if (self.rastro is None and type(v) is tuple and len(v) == 3 and v[0] == "obj"
                and len(niveis) == 1 and not self.s.classes[v[1]].base and (num, v[1]) not in self._rapido_1niv):
            padrao = tuple(nm for nm, tp in self.s.classes[v[1]].campos if not objeto.nao_gravado(tp))
            if niveis[0][2] == padrao:
                av_c = ("classe %s gravada como %s" % (niveis[0][0], c.nome)
                        if niveis[0][0] != c.nome and regras.CLASSES_TROCADAS.get(niveis[0][0]) != c.nome else None)
                tag = 0
                if not av_c and not descartados and len(passos) == 1 and passos[0][4] == 0 and passos[0][5] == 0 and not passos[0][7]:
                    t0 = passos[0][2][0]
                    if not (t0 & 0x5000) and (t0 & 0xff) in (0x04, 0x05) and (not passos[0][6] or (passos[0][0], passos[0][1]) not in regras.ADAPTA):
                        tag = 1
                    elif (t0 & 0xff) == 0x08 and ((t0 >> 8) & 0x50) != 0x10 and not passos[0][6]:
                        tag = 2
                self._rapido_1niv[(num, v[1])] = (len(v[2]), passos, descartados, tag, av_c)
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
                    for _, cs, _ in reversed(niveis):        # visao achatada (a derivada vence)
                        campos0.update(cs)
                if tem_origem: self.aviso("campo novo no destino: %s.%s" % (cn, nm))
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
        """Para cada campo do destino (bases primeiro): de qual nivel e posicao da origem vem o valor.
        O nivel com o mesmo nome de classe tem prioridade; depois os outros, da derivada para a base. Cada campo da
        origem e usado uma vez so; os que sobram sao avisados como descartados."""
        dicts = [{n: j for j, n in enumerate(nomes)} for _, _, nomes in niveis]   # nome repetido: vale o ultimo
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
        """Nome do campo de origem para um campo de destino que mudou de nome."""
        if nm + "64" in campos:
            return nm + "64"
        alt = regras.RENOMEADOS.get((classe, nm))
        if alt in campos:
            return alt
        # 2025+: m_vOffset -> m_vOffsetXYZ (objeto XYZ), m_hash -> m_hashNative (int64),
        # m_..._hash -> m_..._hashAString (texto); Outline2d.m_minmax -> m_minMax
        for suf in ("XYZ", "Native", "AString"):
            if nm + suf in campos:
                return nm + suf
        baixo = nm.lower()
        for k in campos:
            if k.lower() == baixo:
                return k
        return None

    def adapta(self, val, t):
        """Valor da origem com tipo diferente do destino (campo renomeado nas versoes novas)."""
        k = t[0] & 0xff; f = (t[0] >> 8) & 0xff
        if not (isinstance(val, tuple) and val and val[0] == "obj") and not isinstance(val, (bytes, tuple)):
            return val
        nome_src = self.s.classes[val[1]].nome if isinstance(val, tuple) and val and val[0] == "obj" else None
        # vetor fixo de doubles <- objeto XYZ (m_xyz)
        if k == 0x07 and (f & 0x50) == 0x10 and nome_src == "XYZ":
            return dict(val[2])["m_xyz"]
        if k == 0x0e and (f & 0x0f) == 0:
            alvo = self.d.classes[t[-1]].nome
            # LongPair (2 x u32) <- int64
            if alvo == "LongPair" and isinstance(val, bytes) and len(val) == 8:
                return ("raw", val)
            # GUIDvalue <- texto (hash gravado como texto a partir do 2027)
            if alvo == "GUIDvalue" and isinstance(val, tuple) and val[0] == "s":
                import uuid
                try:
                    return ("raw", uuid.UUID(val[1].decode("utf-16-le").strip("{}")).bytes_le)
                except ValueError:
                    self.aviso("texto que nao e GUID virou GUID nulo")
                    return ("raw", bytes(16))
            # ElementId <- AggregatedParameter (2027: o id do parametro virou um caminho; o 1o item e o id antigo)
            if alvo == "ElementId" and nome_src == "AggregatedParameter":
                cam = dict(val[2]).get("m_paramIdPath")
                if isinstance(cam, tuple) and cam[0] == "vet" and cam[1]:
                    if len(cam[1]) > 1:
                        self.aviso("parametro agregado com %d niveis: ficou so o primeiro" % len(cam[1]))
                    return cam[1][0]
                return ("int", -1)
            # objeto XYZ <- vetor fixo de doubles (caminho inverso, por seguranca)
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
            # referencia a objeto que saiu (campo ou classe sem equivalente) ganhou numero: grava de novo sem ele
            self.__init__(self.s, self.d, self.r)
            self.fantasmas = fantasmas
            out = self._raiz(arv, primeiro)
        return out

    def _raiz(self, arv, primeiro=_NAO_DADO):
        _, num, obj = arv
        self.primeiro = self._menor_numero(obj) if primeiro is _NAO_DADO else primeiro
        alvo = self.d.por_nome[self.s.classes[num].nome]
        self.out += _PACK_H(alvo.num)
        self.objeto(obj, alvo.num, alvo.nome if self.rastro is not None else "")
        fila = self.fila; qi = 0
        while qi < len(fila):
            corpo, n, onde = fila[qi]; qi += 1
            if n is None and corpo and corpo[0] == "es":
                for k, b in corpo[1]:
                    if k == "id":                    # ElementId: 64 -> 32 bits no 2023
                        b = _PACK_I((_I64(b, 0) if len(b) == 8 else _I32(b, 0))[0])
                    self.out += b
                continue
            self.objeto(corpo, n, onde)
        return bytes(self.out)
