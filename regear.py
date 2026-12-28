"""
regear.py — pedido de regear dentro de um ticket.

O ticket funciona como um carrinho. O player adiciona:
  • builds do site (tabela `builds`, só as composições liberadas em Gestão →
    Regear) nos tiers 6.0, 7.0, 8.0 ou 8.1, ou uma build digitada;
  • itens que trasharam, descritos à mão (com print no ticket).
Depois envia. A staff (permissão `regear`: Líder, Vice Líder e o cargo Regear)
aprova ou recusa com botão. Aprovado, os itens entram na lista de compras com o
equivalente mais barato em Lymhurst (7.0 = 6.1 = 5.2 = 4.3). Quem compra clica
em Pago: o player é avisado que o regear está no baú da ilha da guild e fecha o
ticket.

Só entram arma, off-hand, elmo, peito e bota — capa, bolsa, comida, poção e
montaria ficam de fora mesmo que a build do site tenha.

Não consulta a API do Albion: o item entra com o aviso "não conferido pela
API" e a staff confere pelo print que o player manda no ticket.

Regras decididas com a liderança em 16/11/2026.
"""

import asyncio
import json
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone

import discord
import requests
from discord import app_commands
from discord.ext import commands, tasks

import config
import cores
import database
from discord_utils import DM_FECHADA, SEM_MENCOES, caber, cortar, log_channel, sem_derrubar
from permissions import has_permission
from view_utils import LoggedModal, LoggedView

AODP = 'https://west.albion-online-data.com/api/v2/stats/prices/'
CIDADE = 'Lymhurst'
LOCAL_BAU = 'no baú da ilha da guild em Lymhurst'

SLOTS = (('main_hand', 'Arma'), ('off_hand', 'Off-hand'), ('head', 'Elmo'),
         ('armor', 'Peito'), ('shoes', 'Bota'))
LISTA_KEY = 'regear_lista_msg'   # "canal:mensagem" da lista de compras
ESPERA_LISTA = 2.5               # s: pedidos de redesenho nesse intervalo viram uma edição só
EDICOES_DEMAIS = 30046           # Discord: edições demais em mensagem com mais de 1 hora
EDITADO_KEY = 'regear_lista_editada'   # hora da última edição de pedido no site

EDITAVEL = ('montando', 'recusado')

# Só composições de PvP têm regear. Quem escolhe é a liderança, no site
# (Gestão → Regear), que grava a lista em guild_config. Antes de alguém salvar
# lá, valem as composições cujo nome contém estas palavras — igual ao site.
COMPS_KEY = 'regear_composicoes'

# Tiers de build com regear (liderança, 16/11/2026). Trash continua livre.
TIERS_BUILD = ((6, 0), (7, 0), (8, 0), (8, 1))
# 8.0 com uma peça em 8.1 (20/11/2026): tank e suporte sobem a armadura, o resto
# (dps, healer, sem classe) sobe a arma.
UPGRADE = '8.0+'
TIERS_BUILD_TXT = '6.0, 7.0, 8.0 ou 8.1'
COMPS_PADRAO = ('clap', 'brawl')


# ── Regras puras (testadas em test_regear.py) ─────────────────────────────────

_ID = re.compile(r'^T(\d+)_(.+?)(?:@(\d+))?$')


def partes(item_id):
    """'T7_2H_CLAYMORE@1' -> (7, '2H_CLAYMORE', 1). None se não for id de item."""
    m = _ID.match(item_id or '')
    if not m:
        return None
    return int(m.group(1)), m.group(2), int(m.group(3) or 0)


def no_tier(item_id, tier, enc):
    """O mesmo item em outro tier/encantamento."""
    p = partes(item_id)
    if not p:
        return item_id
    return 'T' + str(tier) + '_' + p[1] + ('@' + str(enc) if enc else '')


def equivalentes(tier, enc):
    """Combinações com o mesmo poder (tier + encantamento):
    7.0 = 6.1 = 5.2 = 4.3 · 8.0 = 7.1 = 6.2 = 5.3 = 4.4 (liderança, 16/11)."""
    poder = tier + enc
    return [(t, poder - t) for t in range(8, 3, -1) if 0 <= poder - t <= 4]


def parse_tier(texto):
    """'7.1', '7,1', 't7.1', '7' -> (7, 1). None se não der pra entender."""
    m = re.fullmatch(r'\s*[tT]?\s*([4-8])\s*(?:[.,]\s*([0-4]))?\s*', texto or '')
    if not m:
        return None
    return int(m.group(1)), int(m.group(2) or 0)


def fmt_tier(tier, enc):
    return f'{tier}.{enc}'


def fmt_prata(v):
    return f'{int(v or 0):,}'.replace(',', '.')


def itens_da_build(items_json, tier, enc):
    """Os 5 slots do regear de uma build do site, já no tier pedido.

    Slot sem item_id (o site aceita nome livre) entra só com o nome — a staff
    compra olhando o texto."""
    try:
        itens = json.loads(items_json or '{}')
    except (ValueError, TypeError):
        itens = {}
    if not isinstance(itens, dict):
        itens = {}
    saida = []
    for slot, rotulo in SLOTS:
        it = itens.get(slot)
        if not isinstance(it, dict):
            continue
        iid = it.get('item_id') or ''
        if slot == 'off_hand' and (partes(iid) or (0, ''))[1].startswith('2H_'):
            # Arma de duas mãos repetida na off-hand (7 builds do site, 12/2026):
            # não há off-hand para comprar. Como texto, a busca do catálogo a
            # transformava numa segunda arma na compra.
            continue
        certo = corrigir_slot(slot, iid) if iid and partes(iid) else None
        if certo:
            saida.append({'slot': slot, 'rotulo': rotulo,
                          'item_id': no_tier(certo, tier, enc), 'nome': it.get('name') or certo})
        elif it.get('name') or iid:
            # Item de outro tipo no slot (ex.: arma no peito): vai como texto,
            # pra staff conferir, em vez de comprar a peça errada.
            saida.append({'slot': slot, 'rotulo': rotulo, 'item_id': '', 'nome': it.get('name') or iid})
    return saida


_PECA_DO_SLOT = {'head': 'HEAD', 'armor': 'ARMOR', 'shoes': 'SHOES'}


def corrigir_slot(slot, item_id):
    """O item certo pra este slot, ou None se não der pra saber.

    O importador de planilha do site procurava o nome sem olhar a coluna:
    "INFERNAL" no peito virava o Capuz Infernal (nome mais curto do set), e o
    Casaco Infernal sumia da lista de compras (17/11). Peça de armadura no slot
    errado troca pela do mesmo set; arma/off-hand no slot errado não tem
    conserto (None)."""
    p = partes(item_id)
    if not p:
        return None
    tier, base, enc = p
    tipo = base.split('_', 1)[0]
    if slot in _PECA_DO_SLOT:
        quer = _PECA_DO_SLOT[slot]
        if tipo == quer:
            return item_id
        if tipo in _PECA_DO_SLOT.values() and '_' in base:
            return 'T' + str(tier) + '_' + quer + base[len(tipo):] + ('@' + str(enc) if enc else '')
        return None
    if slot == 'main_hand':
        return item_id if tipo in ('MAIN', '2H') else None
    if slot == 'off_hand':
        return item_id if tipo == 'OFF' else None
    return item_id


def corrigir_slots_salvos():
    """Conserta peças no slot errado já gravadas: nas builds do site e nos
    pedidos de regear em aberto. Devolve o que mudou (vai pro log)."""
    rotulos = dict(SLOTS)
    conn = database.get_connection()
    try:
        c = conn.cursor()
        avisos = []
        c.execute('SELECT id, name, category, items_json FROM builds')
        for bid, nome, cat, ij in c.fetchall():
            try:
                itens = json.loads(ij or '{}')
            except (ValueError, TypeError):
                continue
            if not isinstance(itens, dict):
                continue
            mudou = False
            for slot, rotulo in SLOTS:
                it = itens.get(slot)
                iid = it.get('item_id') if isinstance(it, dict) else None
                if not iid or not partes(iid):
                    continue
                certo = corrigir_slot(slot, iid)
                if certo == iid:
                    continue
                if certo:
                    it['item_id'] = certo
                    mudou = True
                    avisos.append(f"build '{nome}' ({cat}): {rotulo} {iid} -> {certo}")
                else:
                    avisos.append(f"build '{nome}' ({cat}): {rotulo} = {iid} não é {rotulo.lower()}, "
                                  "conferir no site")
            if mudou:
                c.execute('UPDATE builds SET items_json=%s WHERE id=%s',
                          (json.dumps(itens, ensure_ascii=False), bid))

        c.execute("SELECT i.id, p.id, p.username, i.itens_json, i.compra_json FROM regear_itens i "
                  "JOIN regear_pedidos p ON p.id = i.pedido_id "
                  "WHERE p.status IN ('montando', 'recusado', 'enviado', 'aprovado', 'pagando')")
        for item_id, pid, quem, ij, cj in c.fetchall():
            try:
                itens = json.loads(ij or '[]')
                compra = json.loads(cj or '[]')
            except (ValueError, TypeError):
                continue
            if not isinstance(itens, list) or not isinstance(compra, list):
                continue
            # calcular_compra gera uma linha por peça com item_id, na mesma
            # ordem; as peças digitadas resolvidas depois vêm marcadas.
            com_id = [x for x in itens if isinstance(x, dict) and x.get('item_id')]
            compra_id = [y for y in compra if isinstance(y, dict) and y.get('item_id')
                         and not y.get('digitado')]
            alinhado = len(com_id) == len(compra_id)
            trocas, mexidas = [], []
            for n, x in enumerate(com_id):
                if x.get('slot') not in rotulos or not partes(x['item_id']):
                    continue
                certo = corrigir_slot(x['slot'], x['item_id'])
                if not certo or certo == x['item_id']:
                    continue
                trocas.append(f"{rotulos[x['slot']]} {x['item_id']} -> {certo}")
                x['item_id'] = certo
                if alinhado:
                    y = compra_id[n]
                    py, pc = partes(y['item_id']), partes(certo)
                    if py and pc:
                        y['item_id'] = 'T' + str(py[0]) + '_' + pc[1] + ('@' + str(py[2]) if py[2] else '')
                        mexidas.append(y)
            if not trocas:
                continue
            nomes = nomes_pt([y['item_id'] for y in mexidas])
            for y in mexidas:
                y['nome'] = nomes.get(y['item_id']) or y['nome']
            c.execute('UPDATE regear_itens SET itens_json=%s, compra_json=%s WHERE id=%s',
                      (json.dumps(itens, ensure_ascii=False), json.dumps(compra, ensure_ascii=False), item_id))
            avisos.append(f'pedido #{pid} ({quem}): ' + '; '.join(trocas)
                          + ('' if alinhado else ' (lista de compra não conferida: reabrir o item)'))
        conn.commit()
        return avisos
    except Exception:
        conn.rollback()
        raise
    finally:
        database.release(conn)


def so_comps_liberadas(builds, salvo):
    """Só as builds das composições liberadas em Gestão → Regear no site.

    `salvo` é a lista (JSON) de nomes exatos que o site grava. Vazio ou quebrado
    = ninguém configurou ainda: vale o padrão por palavra (clap, brawl)."""
    try:
        lista = json.loads(salvo) if salvo else None
    except ValueError:
        lista = None
    if isinstance(lista, list):
        return [b for b in builds if b['category'] in lista]
    return [b for b in builds if any(p in (b['category'] or '').lower() for p in COMPS_PADRAO)]


# ── Peças digitadas → itens do jogo ───────────────────────────────────────────
# O player digita a build ("casaco inferial 5.2 / elmo de soldado") quando ela
# não está no site, e o trash que o bot não achou. A liderança quer isso na
# lista de cima como item normal (16/11): cada peça é procurada no catálogo.
_TIER_DA_PECA = re.compile(r'\s+[tT]?([4-8])(?:[.,]([0-4]))?\s*$')
_PREFIXO_BUILD = re.compile(r'^\s*build\b(?:\s+d[eao]s?\b)?\s*', re.I)
# Não entram no regear (só arma, off-hand, elmo, peito e bota).
_FORA_DO_REGEAR = ('CAPE', 'MOUNT', '_BAG', 'MEAL', 'POTION', 'SKILLBOOK')


def peca_e_tier(texto, tier, enc):
    """'casaco inferial 5.2' -> ('casaco inferial', 5, 2); sem tier, usa o da build."""
    texto = _PREFIXO_BUILD.sub('', texto or '').strip()
    m = _TIER_DA_PECA.search(texto)
    if m:
        return texto[:m.start()].strip(), int(m.group(1)), int(m.group(2) or 0)
    return texto, tier, enc


def fora_do_regear(item_id):
    return any(k in (item_id or '').upper() for k in _FORA_DO_REGEAR)


def resolver_entrada(c, buscar):
    """Uma entrada digitada da compra -> lista de entradas (uma por peça).

    `buscar(texto)` devolve o unique_name do catálogo ou None. O que não acha
    continua digitado (marcado `tentado`, pra não procurar de novo a cada
    atualização da lista). Capa, montaria etc. são marcadas `tentado`: não mudam.
    O que não achou fica sem marca e é procurado de novo na próxima vez."""
    p0 = re.match(r'^(\d)\.(\d)$', c.get('tier') or '')
    tier, enc = (int(p0.group(1)), int(p0.group(2))) if p0 else (7, 0)
    saida = []
    for bruto in pecas_digitadas(c['nome']):
        texto, t, e = peca_e_tier(bruto, tier, enc)
        uid = buscar(texto) if len(texto) >= 3 else None
        if uid and fora_do_regear(uid):
            saida.append({'item_id': '', 'nome': bruto + ' — não entra no regear',
                          'tier': fmt_tier(t, e), 'preco': 0, 'qtd': c['qtd'], 'tentado': True})
        elif uid:
            saida.append({'item_id': no_tier(uid, t, e), 'nome': texto, 'tier': fmt_tier(t, e),
                          'preco': 0, 'qtd': c['qtd'], 'digitado': True})
        else:
            # Sem 'tentado': uma falha do catálogo (busca que dá erro devolve
            # vazio) não pode prender a peça como digitada pra sempre.
            saida.append({'item_id': '', 'nome': bruto, 'tier': fmt_tier(t, e),
                          'preco': 0, 'qtd': c['qtd']})
    return saida


# Apelidos da guild -> nome do jogo, e palavras que o player escreve mas não
# são parte do nome do item ("BUILD ARVORE: ARMA").
# 'árvore' = Cajado Enraizado (confirmado pela liderança em 19/11; antes apontava
# pro Guarda-bosques e o emoji do ping já usava o Enraizado).
APELIDOS = {'arvore': 'cajado enraizado', 'árvore': 'cajado enraizado',
            # Erros de digitação vistos nos tickets (17/11).
            'assasino': 'assassino', 'solsado': 'soldado'}
PALAVRAS_SOLTAS = {'build', 'arma', 'armas', 'com', 'healer', 'tank', 'dps', 'suporte'}


def variacoes_de_busca(texto):
    """Formas de procurar a peça, da mais fiel pra mais solta.

    O jogo usa o singular onde o player escreve plural: "Quebra-reino",
    "Olho dos Segredos" (17/11: "Quebra Reinos" e "olhos dos segredos" não
    achavam nada)."""
    palavras = [APELIDOS.get(w.lower(), w) for w in re.split(r'[\s:;]+', texto or '')
                if w and w.lower() not in PALAVRAS_SOLTAS]
    base = ' '.join(palavras)
    singular = ' '.join(w[:-1] if len(w) > 3 and w.lower().endswith('s') else w for w in palavras)
    saida = []
    for v in (texto, base, singular):
        if v and v.strip() and v not in saida:
            saida.append(v)
    return saida


def _normal(texto):
    """Minúsculo, sem acento e com hífen virando espaço: "Quebra-reino" = "quebra reino"."""
    s = unicodedata.normalize('NFKD', (texto or '').lower().replace('-', ' '))
    return ' '.join(''.join(ch for ch in s if not unicodedata.combining(ch)).split())


def _base_do_item(uid):
    """T8_MAIN_MACE_HELL@2 -> MAIN_MACE_HELL: o mesmo item em qualquer tier."""
    return re.sub(r'^T\d+_', '', (uid or '').split('@')[0])


def escolher_item(texto, linhas):
    """O item que o nome digitado quer dizer, sem chutar (BUG-R2, revisão de 12/2026).

    `linhas` são (unique_name, nome, ...) do catálogo, na ordem da busca e já só
    as que servem. Devolve ('ok', unique_name), ('ambiguo', [um nome por item]) ou
    ('nada', None). Nome exato (o do jogo tem o título do tier: "Maça do Ancião")
    ou o código do item escolhe; se não, o que começa igual; e 2 ou mais itens
    diferentes ficam para alguém escolher. Antes, "Maça" virava a comum, e não a
    de Íncubo. Mesma regra do site (db.escolher_item)."""
    if not linhas:
        return ('nada', None)
    alvo = _normal(re.sub(r'(?i)(?<!\S)t?[1-8]([.@][0-4])?(?!\S)', '', texto))   # sem o "8.1"
    exatas = [l for l in linhas if alvo in (_normal(l[1]), l[0].lower(), _base_do_item(l[0]).lower())]
    if exatas:
        return ('ok', exatas[0][0])
    grupo = [l for l in linhas if _normal(l[1]).startswith(alvo)] or linhas
    itens = {}
    for l in grupo:
        itens.setdefault(_base_do_item(l[0]), l)
    if len(itens) == 1:
        return ('ok', next(iter(itens.values()))[0])
    return ('ambiguo', [l[1] for l in itens.values()])


def _buscar_no_catalogo(texto):
    """unique_name da peça digitada, ou None (não achou, ou serve para mais de um
    item: fica digitada para a staff escolher)."""
    from market import _search_items
    for tentativa in variacoes_de_busca(texto):
        r = escolher_item(tentativa, [x for x in _search_items(tentativa, 40) or [] if partes(x[0])])
        if r[0] == 'ok':
            return r[1]
        if r[0] == 'ambiguo':
            return None   # a variação mais solta só acharia mais itens
    return None


def precisa_resolver(x):
    """Entrada digitada que ainda vale procurar. Só 'não entra no regear' é
    definitivo — o 'tentado' antigo (de antes de 17/11) prendia peça boa."""
    return not x.get('item_id') and not (x.get('tentado') and 'não entra no regear' in (x.get('nome') or ''))


def _chave_peca(p):
    """O que faz duas entradas da compra serem a mesma peça: o item do jogo (com
    tier e encantamento) ou, na digitada, o nome e o tier."""
    if p.get('item_id'):
        return ('id', p['item_id'])
    return ('nome', (p.get('nome') or '').strip().lower(), str(p.get('tier', '')))


def remapear_marcas(c, item_id, antes, depois):
    """Leva as marcas de compra (feitas no site, por posição na compra) para a
    posição nova de cada peça (BUG-R3). A peça que sumiu, como a digitada que
    virou duas, perde a marca. Mesma regra do site (db.remapear_marcas). A tabela
    é do site: sem ela, não há marca para levar."""
    c.execute("SELECT to_regclass('regear_compra_marca')")
    if c.fetchone()[0] is None:
        return
    livres = {}
    for j, p in enumerate(depois):
        livres.setdefault(_chave_peca(p), []).append(j)
    destino = {}
    for i, p in enumerate(antes):
        fila = livres.get(_chave_peca(p))
        if fila:
            destino[i] = fila.pop(0)
    c.execute('SELECT idx, unidade, marcado_por, marcado_em FROM regear_compra_marca WHERE item_id=%s',
              (item_id,))
    marcas = c.fetchall()
    c.execute('DELETE FROM regear_compra_marca WHERE item_id=%s', (item_id,))
    for idx, unidade, por, em in marcas:
        j = destino.get(idx)
        if j is not None and unidade < int(depois[j].get('qtd') or 1):
            c.execute('INSERT INTO regear_compra_marca (item_id, idx, unidade, marcado_por, marcado_em) '
                      'VALUES (%s, %s, %s, %s, %s)', (item_id, j, unidade, por, em))


def resolver_digitados():
    """Procura no catálogo as peças digitadas dos pedidos aprovados e grava.

    Roda ao atualizar a lista e a cada ~5 min. Devolve (itens mudados, peças
    que o catálogo não achou)."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT i.id, i.compra_json FROM regear_itens i JOIN regear_pedidos p "
                  "ON p.id = i.pedido_id WHERE p.status = 'aprovado'")
        mudou, nao_achados = 0, []
        for iid, compra_json in c.fetchall():
            compra = json.loads(compra_json or '[]')
            if not any(precisa_resolver(x) for x in compra):
                continue
            nova = []
            for x in compra:
                nova += resolver_entrada(x, _buscar_no_catalogo) if precisa_resolver(x) else [x]
            ids = [x['item_id'] for x in nova if x.get('digitado')]
            if ids:
                nomes = nomes_pt(ids)
                for x in nova:
                    if x.get('digitado'):
                        x['nome'] = nomes.get(x['item_id']) or x['nome']
            nao_achados += [x['nome'] for x in nova if precisa_resolver(x)]
            if nova != compra:
                # Só grava se a lista ainda é a que foi lida: a staff pode ter salvo
                # no site durante a busca no catálogo, e o bot gravava por cima
                # (BUG-R9, revisão de dezembro). Esse item fica para a próxima rodada.
                c.execute("UPDATE regear_itens SET compra_json=%s WHERE id=%s "
                          "AND compra_json IS NOT DISTINCT FROM %s",
                          (json.dumps(nova, ensure_ascii=False), iid, compra_json))
                if c.rowcount:
                    remapear_marcas(c, iid, compra, nova)
                    mudou += 1
        conn.commit()
        return mudou, nao_achados
    except Exception:
        conn.rollback()
        raise
    finally:
        database.release(conn)


def mais_barato(item_id, tier, enc, precos):
    """(id, preço) do equivalente mais barato com preço conhecido, ou None."""
    melhor = None
    for t, e in equivalentes(tier, enc):
        cand = no_tier(item_id, t, e)
        p = precos.get(cand) or 0
        if p > 0 and (melhor is None or p < melhor[1]):
            melhor = (cand, p)
    return melhor


def calcular_compra(item, precos, nomes):
    """Lista do que comprar para um item do pedido (build ou trash)."""
    compra = []
    qtd = item['qtd'] or 1
    for it in json.loads(item['itens_json'] or '[]'):
        if not it.get('item_id'):
            # Peça digitada com tier próprio: a do "8.0 + upgrade" é 8.1 (BUG-R7).
            compra.append({'item_id': '', 'nome': it['nome'], 'tier': it.get('tier') or fmt_tier(item['tier'], item['enc']),
                           'preco': 0, 'qtd': qtd})
            continue
        # Tier da própria peça (no "8.0 + upgrade" uma delas é 8.1).
        pt = partes(it['item_id'])
        achou = mais_barato(it['item_id'], pt[0] if pt else item['tier'], pt[2] if pt else item['enc'], precos)
        iid, preco = achou if achou else (it['item_id'], 0)
        t, _, e = partes(iid)
        compra.append({'item_id': iid, 'nome': nomes.get(iid) or it['nome'],
                       'tier': fmt_tier(t, e), 'preco': preco, 'qtd': qtd})
    return compra


_TIER_NO_NOME = re.compile(r'\s+d[oa]s?\s+(Iniciante|Novato|Aprendiz|Adepto|Perito|Mestre|'
                           r'Grão-[Mm]estre|Ancião)\s*$')


def sem_tier_no_nome(nome):
    """'Sapatos de Espreitador do Perito' -> 'Sapatos de Espreitador'."""
    return _TIER_NO_NOME.sub('', nome or '').strip() or nome


def agregar(linhas):
    """[(compra_json, username)] -> itens somados, o que custa mais primeiro."""
    soma = {}
    for compra_json, quem in linhas:
        for c in json.loads(compra_json or '[]'):
            p = partes(c['item_id']) if c['item_id'] else None
            if p:
                # Equivalentes juntos: 6.1 e 5.2 da mesma peça são o mesmo 7.0
                # (liderança, 16/11). Chave = peça + poder; o nome perde o
                # "do Mestre/Perito…", que muda com o tier.
                chave = p[1] + '|' + str(p[0] + p[2])
                c = dict(c, nome=sem_tier_no_nome(c['nome']),
                         tier=' = '.join(fmt_tier(t, e) for t, e in equivalentes(p[0], p[2])))
            else:
                chave = c['nome'] + '|' + c['tier']
            a = soma.setdefault(chave, dict(c, qtd=0, quem=[]))
            a['qtd'] += c['qtd']
            if quem not in a['quem']:
                a['quem'].append(quem)
    return sorted(soma.values(), key=lambda a: (-(a['preco'] or 0) * a['qtd'], a['nome']))


def botoes_do_status(status):
    if status in EDITAVEL:
        return DO_PLAYER
    if status == 'enviado':
        return ('aprovar', 'recusar')
    if status == 'aprovado':
        return ('pago',)
    return ()


DO_PLAYER = ('build', 'trash', 'remover', 'enviar')
DA_STAFF = ('aprovar', 'recusar', 'pago')


# ── Banco ─────────────────────────────────────────────────────────────────────

def _q(sql, params=(), fetch=None, commit=False):
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute(sql, params)
        r = None
        if fetch == 'one':
            r = c.fetchone()
        elif fetch == 'all':
            r = c.fetchall()
        elif fetch == 'rowcount':
            r = c.rowcount
        if commit:
            conn.commit()
        return r
    finally:
        database.release(conn)


def _lista_ph(n):
    """'%s,%s,%s' — só marcadores; os valores vão como parâmetro."""
    return ','.join(['%s'] * n)


MSG_TICKET = ('Monte seu pedido na mensagem abaixo:\n\n'
              '**➕ Build** — morreu com a build da guild: escolha a composição, a classe, a build '
              'e o tier (6.0, 7.0, 8.0 ou 8.1). Build fora da lista: **Outra — digitar a build**.\n'
              '**➕ Item trashado** — só algumas peças: escreva o item, o tier e a quantidade.\n'
              '📸 **Mande o print da morte aqui no ticket** — sem print o pedido não é enviado.\n'
              '**📨 Enviar pedido** — quando terminar.\n\n'
              'Entram só arma, off-hand, elmo, peito e bota. Quando o regear for pago, você é '
              'avisado e o ticket fecha sozinho.')
MSG_TICKET_16_11 = ('Monte seu pedido na mensagem abaixo:\n\n'
                    '**➕ Build** — morreu com a build da guild: escolha a build, o tier e a morte.\n'
                    '**➕ Item trashado** — só algumas peças: descreva o item e **mande o print aqui**.\n'
                    '**📨 Enviar pedido** — quando terminar.\n\n'
                    'Entram só arma, off-hand, elmo, peito e bota.')


def init_tabelas():
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS regear_pedidos (
            id SERIAL PRIMARY KEY, channel_id TEXT UNIQUE NOT NULL,
            discord_id TEXT NOT NULL, username TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'montando', msg_id TEXT DEFAULT '',
            aprovado_por TEXT DEFAULT '', aprovado_em TIMESTAMP,
            pago_por TEXT DEFAULT '', pago_em TIMESTAMP,
            motivo_recusa TEXT DEFAULT '', created_at TIMESTAMP DEFAULT NOW())''')
        c.execute('''CREATE TABLE IF NOT EXISTS regear_itens (
            id SERIAL PRIMARY KEY, pedido_id INTEGER NOT NULL,
            tipo TEXT NOT NULL, titulo TEXT NOT NULL,
            tier INTEGER NOT NULL, enc INTEGER NOT NULL DEFAULT 0,
            qtd INTEGER NOT NULL DEFAULT 1, morte_id BIGINT,
            morte_info TEXT DEFAULT '', avisos TEXT DEFAULT '',
            itens_json TEXT DEFAULT '[]', compra_json TEXT DEFAULT '[]',
            created_at TIMESTAMP DEFAULT NOW())''')
        # A mesma morte não vira dois regears — nem no mesmo pedido, nem em outro.
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS regear_morte_unica '
                  'ON regear_itens (morte_id) WHERE morte_id IS NOT NULL')
        c.execute('CREATE INDEX IF NOT EXISTS idx_regear_itens_pedido ON regear_itens (pedido_id)')
        # Quando o player foi lembrado de enviar (ticket parado — ver pedidos_parados).
        c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='regear_pedidos' "
                  "AND column_name='lembrete_em'")
        if not c.fetchone():
            c.execute('ALTER TABLE regear_pedidos ADD COLUMN IF NOT EXISTS lembrete_em TIMESTAMP')
        # Conferência da morte na API depois que o player posta (19/11/2026).
        c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='regear_itens' "
                  "AND column_name='conf_estado'")
        if not c.fetchone():
            c.execute("ALTER TABLE regear_itens ADD COLUMN IF NOT EXISTS conf_estado TEXT DEFAULT ''")
            c.execute('ALTER TABLE regear_itens ADD COLUMN IF NOT EXISTS conf_proxima TIMESTAMP')
            c.execute('ALTER TABLE regear_itens ADD COLUMN IF NOT EXISTS conf_tentativas INTEGER DEFAULT 0')
            # Builds de pedidos abertos de antes disso também entram na conferência.
            c.execute("UPDATE regear_itens i SET conf_estado='pendente' FROM regear_pedidos p "
                      "WHERE p.id = i.pedido_id AND i.tipo = 'build' AND i.morte_id IS NULL "
                      "AND p.status IN ('montando', 'recusado', 'enviado', 'aprovado')")
        # "Voltar pro baú sem ticket" (site, 24/11/2026): pedido pago cujo ticket
        # foi apagado volta pra aprovado com esta marca. O site também cria a
        # coluna (quem subir primeiro cria).
        c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='regear_pedidos' "
                  "AND column_name='sem_ticket'")
        if not c.fetchone():
            c.execute('ALTER TABLE regear_pedidos ADD COLUMN IF NOT EXISTS sem_ticket BOOLEAN DEFAULT FALSE')
        # Fechar o ticket guarda o estado e as mortes do pedido; reabrir devolve
        # (BUG-R1, revisão de dezembro de 2026).
        c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='regear_pedidos' "
                  "AND column_name='status_antes'")
        if not c.fetchone():
            c.execute("ALTER TABLE regear_pedidos ADD COLUMN IF NOT EXISTS status_antes TEXT DEFAULT ''")
            c.execute('ALTER TABLE regear_itens ADD COLUMN IF NOT EXISTS morte_id_antes BIGINT')
        # Recusado e não reenviado também lembra e fecha, contando da recusa
        # (BUG-R10, revisão de 12/2026). Os recusados de antes contam do deploy.
        c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='regear_pedidos' "
                  "AND column_name='recusado_em'")
        if not c.fetchone():
            c.execute('ALTER TABLE regear_pedidos ADD COLUMN IF NOT EXISTS recusado_em TIMESTAMP')
            c.execute("UPDATE regear_pedidos SET recusado_em=NOW(), lembrete_em=NULL WHERE status='recusado'")
        # Ticket reaberto recomeça a conta do prazo (V3-10, revisão de 28/12/2026).
        c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='regear_pedidos' "
                  "AND column_name='reaberto_em'")
        if not c.fetchone():
            c.execute('ALTER TABLE regear_pedidos ADD COLUMN IF NOT EXISTS reaberto_em TIMESTAMP')
        # Quem aprovou na fila do site (28/12/2026), à espera do laço. O site também cria.
        c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='regear_pedidos' "
                  "AND column_name='aprovado_site'")
        if not c.fetchone():
            c.execute("ALTER TABLE regear_pedidos ADD COLUMN IF NOT EXISTS aprovado_site TEXT DEFAULT ''")
        # Digitadas que ficaram sem conferir antes de 19/11 à noite (só a build do
        # site era conferida): agora a arma digitada também vale.
        c.execute("UPDATE regear_itens SET conf_estado='pendente' WHERE conf_estado='sem_arma' "
                  "AND itens_json LIKE %s", ('%"livre"%',))
        # Quem é da permissão 'regear' por padrão está em database.PERMISSOES_PADRAO.
        c.execute('INSERT INTO ticket_messages (ticket_type, title, message) VALUES (%s, %s, %s) '
                  'ON CONFLICT (ticket_type) DO NOTHING',
                  ('regear', '🛡️ Regear XnoMercy', MSG_TICKET))
        # O texto de 16/11 ainda pedia "a morte" (etapa que saiu). Troca só se
        # ninguém editou — texto mudado no site/comando fica como está.
        c.execute('UPDATE ticket_messages SET message=%s WHERE ticket_type=%s AND message=%s',
                  (MSG_TICKET, 'regear', MSG_TICKET_16_11))
        conn.commit()
    finally:
        database.release(conn)


_P_CAMPOS = ('id', 'channel_id', 'discord_id', 'username', 'status', 'msg_id',
             'aprovado_por', 'pago_por', 'motivo_recusa')
_SEL_PEDIDO = ('SELECT id, channel_id, discord_id, username, status, msg_id, '
               'aprovado_por, pago_por, motivo_recusa FROM regear_pedidos ')
_I_CAMPOS = ('id', 'pedido_id', 'tipo', 'titulo', 'tier', 'enc', 'qtd', 'morte_id',
             'morte_info', 'avisos', 'itens_json', 'compra_json')
_SEL_ITENS = ('SELECT id, pedido_id, tipo, titulo, tier, enc, qtd, morte_id, '
              'morte_info, avisos, itens_json, compra_json FROM regear_itens '
              'WHERE pedido_id=%s ORDER BY id')


def criar_pedido(channel_id, discord_id, username):
    r = _q('INSERT INTO regear_pedidos (channel_id, discord_id, username) VALUES (%s, %s, %s) '
           'RETURNING id', (str(channel_id), str(discord_id), username), fetch='one', commit=True)
    return r[0]


def get_pedido(pid):
    r = _q(_SEL_PEDIDO + 'WHERE id=%s', (pid,), fetch='one')
    return dict(zip(_P_CAMPOS, r)) if r else None


def get_itens(pid):
    return [dict(zip(_I_CAMPOS, r)) for r in _q(_SEL_ITENS, (pid,), fetch='all')]


def set_msg(pid, msg_id):
    _q('UPDATE regear_pedidos SET msg_id=%s WHERE id=%s', (str(msg_id), pid), commit=True)


# Cada troca de estado só acontece se o pedido ainda estiver no estado de
# origem: dois cliques ao mesmo tempo não aprovam (nem pagam) duas vezes.
# Todo jeito de sair de 'enviado' apaga a marca do site (aprovado_site): um pedido
# recusado e reenviado não pode ser aprovado por uma marca antiga.

def enviar(pid):
    return _q("UPDATE regear_pedidos SET status='enviado', motivo_recusa='' "
              "WHERE id=%s AND status IN ('montando','recusado')",
              (pid,), fetch='rowcount', commit=True) > 0


def recusar(pid, motivo):
    # recusado_em e o lembrete zerado: o recusado lembra e fecha como o montando (BUG-R10).
    return _q("UPDATE regear_pedidos SET status='recusado', motivo_recusa=%s, recusado_em=NOW(), "
              "lembrete_em=NULL, aprovado_site='' WHERE id=%s AND status='enviado'", (motivo, pid),
              fetch='rowcount', commit=True) > 0


def pagar(pid, quem):
    return _q("UPDATE regear_pedidos SET status='pago', pago_por=%s, pago_em=NOW() "
              "WHERE id=%s AND status='aprovado'", (quem, pid), fetch='rowcount', commit=True) > 0


def concluir_pagos_pelo_site():
    """'pagando' (marcado no site) -> 'pago'. Devolve os pedidos que virou.

    O UPDATE ... RETURNING é o que garante que cada um é avisado uma vez só,
    mesmo que dois ciclos se encostem."""
    rows = _q("UPDATE regear_pedidos SET status='pago', pago_em=NOW() WHERE status='pagando' "
              "RETURNING " + ', '.join(_P_CAMPOS), fetch='all', commit=True)
    return [dict(zip(_P_CAMPOS, r)) for r in rows or []]


def aprovados_pelo_site():
    """[(pedido, quem)] aprovados na fila do site (Gestão → Regear) e ainda por concluir."""
    rows = _q('SELECT ' + ', '.join(_P_CAMPOS) + ", aprovado_site FROM regear_pedidos WHERE status='enviado' "
              "AND COALESCE(aprovado_site, '') <> '' ORDER BY id", fetch='all')
    return [(dict(zip(_P_CAMPOS, r)), r[-1]) for r in rows or []]


def aprovar(pid, aprovador, compras, pelo_site=False):
    """Grava a lista de compra de cada item e aprova, numa transação só.

    pelo_site: só se a marca do site ainda está lá."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE regear_pedidos SET status='aprovado', aprovado_por=%s, aprovado_em=NOW(), "
                  "aprovado_site='' WHERE id=%s AND status='enviado'"
                  + (" AND COALESCE(aprovado_site, '') <> ''" if pelo_site else ''), (aprovador, pid))
        if c.rowcount == 0:
            conn.rollback()
            return False
        for item_id, compra in compras.items():
            c.execute('UPDATE regear_itens SET compra_json=%s WHERE id=%s AND pedido_id=%s',
                      (json.dumps(compra, ensure_ascii=False), item_id, pid))
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        database.release(conn)


def add_item(pid, tipo, titulo, tier, enc, qtd, morte_id, morte_info, avisos, itens):
    """id do item; None se a morte já foi usada; 'travado' se já foi enviado."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT status FROM regear_pedidos WHERE id=%s FOR UPDATE', (pid,))
        r = c.fetchone()
        if not r or r[0] not in EDITAVEL:
            conn.rollback()
            return 'travado'
        c.execute('INSERT INTO regear_itens (pedido_id, tipo, titulo, tier, enc, qtd, morte_id, '
                  'morte_info, avisos, itens_json, conf_estado) '
                  'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id',
                  (pid, tipo, titulo, tier, enc, qtd, morte_id, morte_info,
                   '\n'.join(avisos), json.dumps(itens, ensure_ascii=False),
                   'pendente' if tipo == 'build' and morte_id is None else ''))
        iid = c.fetchone()[0]
        conn.commit()
        return iid
    except Exception as e:
        conn.rollback()
        if database.violacao_de_unicidade(e):
            return None
        raise
    finally:
        database.release(conn)


def remover_item(pid, item_id):
    return _q("DELETE FROM regear_itens WHERE id=%s AND pedido_id=%s AND pedido_id IN "
              "(SELECT id FROM regear_pedidos WHERE status IN ('montando','recusado'))",
              (item_id, pid), fetch='rowcount', commit=True) > 0


# Com o pedido nestes estados, o regear já está na mão da staff: só ela fecha o
# ticket. Antes o player fechava, seguindo o rodapé "Clique em Fechar quando
# resolver", e cancelava o próprio regear aprovado sem saber (BUG-R1).
SO_STAFF_FECHA = ('enviado', 'aprovado', 'pagando')


def status_do_canal(channel_id):
    """Status do pedido de regear deste ticket, ou None se não há pedido."""
    r = _q('SELECT status FROM regear_pedidos WHERE channel_id=%s', (str(channel_id),), fetch='one')
    return r[0] if r else None


def cancelar_por_canal(channel_id):
    """Ticket fechado antes de pagar: o pedido sai da lista e as mortes ficam
    livres pra um pedido novo. Guarda o estado e as mortes de antes, que o
    reabrir devolve (restaurar_por_canal). Devolve o estado de antes, ou None
    se não cancelou nada."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE regear_pedidos SET status_antes=status, status='cancelado', aprovado_site='' WHERE channel_id=%s "
                  "AND status IN ('montando','enviado','recusado','aprovado') RETURNING id, status_antes",
                  (str(channel_id),))
        r = c.fetchone()
        if r:
            c.execute('UPDATE regear_itens SET morte_id_antes=morte_id, morte_id=NULL WHERE pedido_id=%s',
                      (r[0],))
        conn.commit()
        return r[1] if r else None
    finally:
        database.release(conn)


def restaurar_por_canal(channel_id):
    """Ticket reaberto: o pedido cancelado ao fechar volta ao estado de antes.

    Devolve (id, status, mortes_presas), ou None se não havia o que devolver.
    Morte que entrou em outro pedido nesse meio tempo fica no outro (a mesma
    morte não vira dois regears); se o pedido era aprovado, volta para
    'enviado', para a staff conferir e aprovar de novo."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT id, status_antes FROM regear_pedidos WHERE channel_id=%s AND status='cancelado' "
                  "AND COALESCE(status_antes, '') <> '' FOR UPDATE", (str(channel_id),))
        r = c.fetchone()
        if not r:
            conn.rollback()
            return None
        pid, status = r
        c.execute('UPDATE regear_itens i SET morte_id=i.morte_id_antes, morte_id_antes=NULL '
                  'WHERE i.pedido_id=%s AND i.morte_id_antes IS NOT NULL AND NOT EXISTS '
                  '(SELECT 1 FROM regear_itens o WHERE o.morte_id=i.morte_id_antes)', (pid,))
        c.execute('SELECT COUNT(*) FROM regear_itens WHERE pedido_id=%s AND morte_id_antes IS NOT NULL', (pid,))
        presas = c.fetchone()[0]
        c.execute('UPDATE regear_itens SET morte_id_antes=NULL WHERE pedido_id=%s', (pid,))
        if presas and status == 'aprovado':
            status = 'enviado'
        c.execute("UPDATE regear_pedidos SET status=%s, status_antes='', reaberto_em=NOW(), lembrete_em=NULL "
                  "WHERE id=%s", (status, pid))
        conn.commit()
        return pid, status, presas
    except Exception:
        conn.rollback()
        raise
    finally:
        database.release(conn)


def desmarcar_sem_ticket_reaberto():
    """Tira a marca "sem ticket" dos pedidos abertos cujo ticket está aberto
    (reaberto no Discord, ou marcado por engano: no site o botão aparece em todo
    pago). Com a marca, a limpeza de ticket fechado pulava o pedido para sempre
    (BUG-R8). Devolve quantos."""
    return _q("UPDATE regear_pedidos p SET sem_ticket=FALSE WHERE COALESCE(p.sem_ticket, FALSE) "
              "AND p.status IN ('montando','enviado','recusado','aprovado') "
              "AND EXISTS (SELECT 1 FROM tickets t WHERE t.channel_id = p.channel_id AND t.status = 'open')",
              fetch='rowcount', commit=True)


def pedidos_em_aberto():
    """[(id, channel_id, ticket_aberto)] dos pedidos que ainda não foram pagos.

    Fora os devolvidos pelo site SEM ticket (sem_ticket, 24/11): o ticket deles
    foi apagado de propósito — cancelar desfaria o "Voltar pro baú"."""
    return _q("SELECT p.id, p.channel_id, EXISTS (SELECT 1 FROM tickets t WHERE t.channel_id = p.channel_id "
              "AND t.status = 'open') FROM regear_pedidos p "
              "WHERE p.status IN ('montando','enviado','recusado','aprovado') "
              "AND NOT COALESCE(p.sem_ticket, FALSE)", fetch='all') or []


def orfaos(pedidos, canal_existe):
    """Canais de pedido cujo ticket já foi fechado ou apagado.

    Fechar pelo botão já cancelava; isto pega o resto — canal apagado na mão
    ou pelo /arquivar, e ticket fechado antes do cancelamento existir — que
    ficava 'aprovado' na lista de compras pra sempre (17/11)."""
    return sorted({canal for _, canal, aberto in pedidos if not aberto or not canal_existe(canal)})


LEMBRAR_HORAS = 24    # pedido nunca enviado: lembra o player
FECHAR_HORAS = 48     # e fecha o ticket (17/11: ticket esquecido prendia o player)


def pedidos_parados():
    """[(id, channel_id, discord_id, fechar, status)] dos pedidos parados há mais de
    LEMBRAR_HORAS que ainda não foram lembrados ou já passaram do prazo de fechar:
    montando e nunca enviado (conta da abertura) ou recusado e não reenviado
    (conta da recusa, BUG-R10; antes ficava aberto para sempre e prendia a morte).
    Ticket reaberto conta de quando reabriu."""
    rows = _q("SELECT id, channel_id, discord_id, desde < NOW() - make_interval(hours => %s), status "
              "FROM (SELECT id, channel_id, discord_id, status, lembrete_em, "
              "GREATEST(CASE WHEN status='recusado' THEN recusado_em ELSE created_at END, reaberto_em) AS desde "
              "FROM regear_pedidos WHERE status IN ('montando', 'recusado')) p "
              "WHERE desde < NOW() - make_interval(hours => %s) "
              "AND (lembrete_em IS NULL OR desde < NOW() - make_interval(hours => %s))",
              (FECHAR_HORAS, LEMBRAR_HORAS, FECHAR_HORAS), fetch='all') or []
    return [(r[0], r[1], r[2], bool(r[3]), r[4]) for r in rows]


def marcar_lembrete(pid):
    return _q('UPDATE regear_pedidos SET lembrete_em=NOW() WHERE id=%s AND lembrete_em IS NULL',
              (pid,), fetch='rowcount', commit=True) > 0


def pedidos_aprovados():
    return _q("SELECT id, channel_id FROM regear_pedidos WHERE status='aprovado' ORDER BY id",
              fetch='all') or []


def linhas_aprovadas():
    return _q("SELECT i.compra_json, p.username FROM regear_itens i "
              "JOIN regear_pedidos p ON p.id=i.pedido_id WHERE p.status='aprovado' "
              "ORDER BY p.id, i.id", fetch='all')


def get_builds():
    rows = _q("SELECT id, name, category, COALESCE(funcao, '') FROM builds ORDER BY category, name",
              fetch='all')
    return [{'id': r[0], 'name': r[1], 'category': r[2] or 'geral', 'funcao': r[3] or ''} for r in rows]


def get_build(build_id):
    r = _q("SELECT id, name, items_json, COALESCE(funcao, '') FROM builds WHERE id=%s", (build_id,), fetch='one')
    return {'id': r[0], 'name': r[1], 'items_json': r[2], 'funcao': r[3]} if r else None


def peca_do_upgrade(funcao):
    """Slot e nome da peça que vai pra 8.1 no "8.0 + upgrade"."""
    return ('armor', 'armadura') if funcao in ('tank', 'suporte') else ('main_hand', 'arma')


def aplicar_upgrade(itens, funcao):
    """Build 8.0 -> a peça da classe vai pra 8.1. Devolve (itens, rótulo) ou (itens, '') se não tem a peça.

    A peça só no nome (sem item no site) também vai: entra digitada, em 8.1. Antes
    ficava 8.0, sem aviso (BUG-R7, revisão de dezembro)."""
    slot, peca = peca_do_upgrade(funcao)
    saida, mudou = [], False
    for i in itens:
        if i.get('slot') == slot and (i.get('item_id') or i.get('nome')):
            i = dict(i, item_id=no_tier(i['item_id'], 8, 1)) if i.get('item_id') else dict(i, tier='8.1')
            mudou = True
        saida.append(i)
    return saida, (peca + ' 8.1' if mudou else '')


def nomes_pt(ids):
    ids = sorted({i for i in ids if i})
    if not ids:
        return {}
    rows = _q('SELECT unique_name, name_pt FROM items_catalog WHERE unique_name IN ('
              + _lista_ph(len(ids)) + ')', tuple(ids), fetch='all')
    return {u: n for u, n in rows if n}


# ── Rede (Albion) ─────────────────────────────────────────────────────────────

def _get_json(url, params=None):
    for _ in (1, 2):
        try:
            r = requests.get(url, params=params, timeout=config.ALBION_TIMEOUT,
                             headers={'User-Agent': config.ALBION_USER_AGENT})
            if r.ok:
                return r.json()
        except (requests.RequestException, ValueError) as e:
            print('[regear] ' + url[:80] + ': ' + repr(e))
    return None


def precos_lymhurst(ids):
    """{id: menor preço de venda em Lymhurst} — qualquer qualidade serve."""
    ids = sorted({i for i in ids if i})
    precos = {}
    for k in range(0, len(ids), 40):
        dados = _get_json(AODP + ','.join(ids[k:k + 40]), {'locations': CIDADE}) or []
        for d in dados:
            p = d.get('sell_price_min') or 0
            iid = d.get('item_id')
            if p > 0 and iid and (iid not in precos or p < precos[iid]):
                precos[iid] = p
    return precos


# ── Mensagens ─────────────────────────────────────────────────────────────────

STATUS_TXT = {
    'montando': '📝 Montando — adicione o que perdeu e clique em **Enviar pedido**.',
    'enviado': '⏳ Enviado — aguardando a staff aprovar.',
    'recusado': '❌ Recusado — corrija e envie de novo.',
    'aprovado': '✅ Aprovado — na lista de compras.',
    'pagando': '💰 Marcado como pago no site — avisando…',
    'pago': '💰 Pago — o regear está ' + LOCAL_BAU + '.',
    'cancelado': '🚫 Cancelado.',
}


SITE_REGEAR = 'no site, em Gestão → Regear'


def _plural(n, um, varios):
    return f'{n} {um if n == 1 else varios}'


def _item_do_pedido(linha):
    return re.match(r'\*\*\d+\. ', linha) is not None


def _aviso_pedido(fora):
    n = sum(1 for linha in fora if _item_do_pedido(linha))
    return f'_… e mais {_plural(n, "item", "itens")} do pedido: veja tudo {SITE_REGEAR}._'


def _aviso_lista(fora):
    itens = [linha for linha in fora if linha.startswith(('**', '• ')) and not linha.startswith('**📝')]
    dig = sum(1 for linha in itens if linha.startswith('• '))
    partes = ([_plural(len(itens) - dig, 'item', 'itens')] if len(itens) > dig else []) + \
             ([_plural(dig, 'digitado pelo player', 'digitados pelo player')] if dig else [])
    return '_… e mais ' + ' e '.join(partes or ['coisas']) + f': a lista inteira está {SITE_REGEAR}._'


def montar_embed(pedido, itens):
    cor = {'aprovado': cores.VERDE, 'pago': cores.VERDE, 'recusado': cores.VERMELHO,
           'cancelado': cores.VERMELHO}.get(pedido['status'], cores.OURO)
    e = discord.Embed(title='🛡️ Regear — ' + pedido['username'], color=cor)
    linhas = [STATUS_TXT.get(pedido['status'], pedido['status'])]
    if pedido['status'] == 'recusado' and pedido['motivo_recusa']:
        linhas.append('**Motivo:** ' + pedido['motivo_recusa'])
    if pedido['aprovado_por']:
        linhas.append('Aprovado por **' + pedido['aprovado_por'] + '**')
    if pedido['pago_por']:
        linhas.append('Pago por **' + pedido['pago_por'] + '**')
    linhas.append('')
    if not itens:
        linhas.append('_Nada adicionado ainda._')
    total = 0
    for n, it in enumerate(itens, 1):
        qtd = ' ×' + str(it['qtd']) if it['tipo'] == 'trash' else ''
        linhas.append(f'**{n}. {it["titulo"]} — {fmt_tier(it["tier"], it["enc"])}{qtd}**')
        compra = json.loads(it['compra_json'] or '[]')
        if compra:
            for c in compra:
                preco = ' — ~' + fmt_prata(c['preco']) if c['preco'] else ' — sem preço'
                linhas.append(f'　🛒 {c["qtd"]}× {c["nome"]} {c["tier"]}{preco}')
                total += (c['preco'] or 0) * c['qtd']
        else:
            pecas = json.loads(it['itens_json'] or '[]')
            if it['tipo'] == 'build' and pecas:
                linhas.append('　' + ' · '.join(p['rotulo'] if p.get('item_id') else p['nome'] for p in pecas))
        if it['morte_info']:
            linhas.append('　💀 ' + it['morte_info'])
        for a in (it['avisos'] or '').splitlines():
            linhas.append('　⚠️ ' + a)
    fim = ['\n**Estimado:** ~' + fmt_prata(total) + ' (preços de ' + CIDADE + ')'] if total else []
    e.description = caber(linhas, 4000, _aviso_pedido, fim=fim, corta_em=_item_do_pedido)
    e.set_footer(text=f'Pedido #{pedido["id"]} · só arma, off-hand, elmo, peito e bota')
    return e


ACOES = {
    'build':   ('➕ Build', discord.ButtonStyle.primary),
    'trash':   ('➕ Item trashado', discord.ButtonStyle.secondary),
    'remover': ('🗑️ Remover', discord.ButtonStyle.secondary),
    'enviar':  ('📨 Enviar pedido', discord.ButtonStyle.success),
    'aprovar': ('✅ Aprovar', discord.ButtonStyle.success),
    'recusar': ('❌ Recusar', discord.ButtonStyle.danger),
    'pago':    ('💰 Pago', discord.ButtonStyle.primary),
}


def montar_view(pedido):
    acoes = botoes_do_status(pedido['status'])
    if not acoes:
        return None
    v = discord.ui.View(timeout=None)
    for a in acoes:
        v.add_item(RegearBotao(a, pedido['id']))
    return v


async def atualizar_carrinho(channel, pid):
    try:
        pedido = await database.run_db(get_pedido, pid)
        itens = await database.run_db(get_itens, pid)
        if not pedido or not pedido['msg_id']:
            return
        msg = await channel.fetch_message(int(pedido['msg_id']))
        await msg.edit(embed=montar_embed(pedido, itens), view=montar_view(pedido))
    except Exception as e:
        print(f'[regear] carrinho #{pid} não atualizado: {e!r}', file=sys.stderr)


def pecas_digitadas(texto):
    """'Quebra Reinos / Elmo, Casaco' -> ['Quebra Reinos', 'Elmo', 'Casaco']."""
    return [p.strip() for p in re.split(r'[/,;\n]+', texto or '') if p.strip()] or [texto]


def embed_lista(agregado):
    e = discord.Embed(title='🛒 Regear — para comprar (' + CIDADE + ')', color=cores.OURO)
    if not agregado:
        e.description = '_Nada pendente._'
        return e
    # Só o que comprar: quantidade, item e tier (pedido da liderança, 16/11).
    # Em ordem de nome, que é como se procura no mercado.
    ordem = lambda a: (a['nome'].lower(), a['tier'])
    linhas = [f'**{a["qtd"]}** {a["nome"]} **{a["tier"]}**'
              for a in sorted((a for a in agregado if a['item_id']), key=ordem)]
    # O que o player DIGITOU (build "Outra", trash fora do catálogo) não é item
    # do jogo: vai num bloco à parte, peça por linha, com de quem é — a staff
    # confere no ticket (às vezes vem capa, montaria, bolsa, que não entram).
    digitados = sorted((a for a in agregado if not a['item_id']), key=ordem)
    if digitados:
        if linhas:
            linhas.append('')
        linhas.append('**📝 Digitados pelo player — conferir no ticket**')
        for a in digitados:
            for peca in pecas_digitadas(a['nome']):
                linhas.append(f'• {a["qtd"]}× {peca} **{a["tier"]}** — {", ".join(a["quem"])}')
    e.description = caber(linhas, 4000, _aviso_lista)
    e.set_footer(text='Atualiza sozinha ao aprovar e ao pagar')
    return e


async def atualizar_lista(guild, logar=False):
    try:
        ref = await database.run_db(database.get_config, LISTA_KEY)
        if not ref or ':' not in ref:
            return
        canal_id, msg_id = (int(x) for x in ref.split(':'))
        canal = guild.get_channel(canal_id)
        if canal is None:
            return
        try:
            await database.run_db(resolver_digitados)
        except Exception as e:
            print(f'[regear] peças digitadas não resolvidas: {e!r}', file=sys.stderr)   # lista sai mesmo assim
        agregado = agregar(await database.run_db(linhas_aprovadas))
        if logar:
            # Cópia da lista no log ao ligar: dá pra conferir sem abrir o Discord.
            print('[regear] lista de compras:\n' + (embed_lista(agregado).description or ''))
        msg = canal.get_partial_message(msg_id)   # edita sem ler a mensagem antes
        try:
            await msg.edit(embed=embed_lista(agregado))
        except discord.NotFound:
            # Apagaram a mensagem da lista: posta outra no mesmo canal em vez
            # de parar de atualizar em silêncio (17/11).
            await _postar_lista_de_novo(canal, agregado)
            print(f'[regear] lista de compras tinha sido apagada; postei outra em #{canal.name}')
        except discord.HTTPException as e:
            if e.code != EDICOES_DEMAIS:
                raise
            # A mensagem tem mais de 1 hora e o Discord parou de aceitar edições
            # nela: posta a lista de novo e apaga a velha (OPS-05).
            await _postar_lista_de_novo(canal, agregado)
            try:
                await msg.delete()
            except discord.HTTPException as e2:
                print(f'[regear] lista de compras velha não apagada: {e2!r}')
            print(f'[regear] o Discord recusou editar a lista de compras (edições demais); '
                  f'postei outra em #{canal.name}')
    except Exception as e:
        print(f'[regear] lista de compras não atualizada: {e!r}', file=sys.stderr)


async def _postar_lista_de_novo(canal, agregado):
    nova = await canal.send(embed=embed_lista(agregado))
    await database.run_db(database.set_config, LISTA_KEY, f'{canal.id}:{nova.id}')


# Redesenho da lista sob pedido (OPS-05, revisão de dezembro). Cada aprovação,
# pagamento e recusa redesenhava a lista inteira na hora, editando a mesma
# mensagem: com a staff pagando vários de uma vez, o Discord recusava (30046) e
# o laço dos pagos ficava parado esperando. Agora os pedidos de ESPERA_LISTA
# segundos viram uma edição só, feita à parte.
_lista_agendada = {}    # guild.id -> tarefa do redesenho
_lista_de_novo = set()  # guild.id que pediu de novo enquanto a lista era redesenhada


def pedir_lista(guild):
    """Agenda um redesenho da lista de compras, se ainda não houver um."""
    tarefa = _lista_agendada.get(guild.id)
    if tarefa is not None and not tarefa.done():
        _lista_de_novo.add(guild.id)
        return
    _lista_agendada[guild.id] = asyncio.create_task(_redesenhar_lista(guild))


async def _redesenhar_lista(guild):
    try:
        while True:
            await asyncio.sleep(ESPERA_LISTA)
            _lista_de_novo.discard(guild.id)
            await atualizar_lista(guild)
            if guild.id not in _lista_de_novo:
                return
    finally:
        _lista_agendada.pop(guild.id, None)


async def calcular_compras(itens):
    """{id do item: lista de compra} com o equivalente mais barato de cada peça."""
    ids = []
    for it in itens:
        for p in json.loads(it['itens_json'] or '[]'):
            if p.get('item_id'):
                # Pelo tier da própria peça: a 8.1 do upgrade saía com preço 0 (BUG-R7).
                pt = partes(p['item_id'])
                t0, e0 = (pt[0], pt[2]) if pt else (it['tier'], it['enc'])
                ids += [no_tier(p['item_id'], t, e) for t, e in equivalentes(t0, e0)]
    precos = await asyncio.to_thread(precos_lymhurst, ids)
    nomes = await database.run_db(nomes_pt, ids)
    return {it['id']: calcular_compra(it, precos, nomes) for it in itens}


# ── Ganchos chamados pelo tickets.py ──────────────────────────────────────────

async def iniciar_pedido(channel, user):
    pid = await database.run_db(criar_pedido, channel.id, user.id, user.display_name)
    pedido = await database.run_db(get_pedido, pid)
    msg = await channel.send(embed=montar_embed(pedido, []), view=montar_view(pedido))
    await database.run_db(set_msg, pid, msg.id)


async def ao_fechar_ticket(channel, guild, quem=None):
    """Ticket fechado: o pedido em aberto é cancelado. Se já estava com a staff
    (enviado ou aprovado), fica registrado no canal de logs, com o jeito de voltar."""
    try:
        antes = await database.run_db(cancelar_por_canal, channel.id)
        if not antes:
            return
        pedir_lista(guild)
        if antes in SO_STAFF_FECHA:
            r = await database.run_db(_q, 'SELECT id FROM regear_pedidos WHERE channel_id=%s',
                                      (str(channel.id),), 'one')
            await log_channel(
                guild, f'🔒 **{quem or "O bot"}** fechou o ticket {channel.mention} com o pedido de regear '
                       f'#{r[0] if r else "?"} **{antes}**. O pedido foi cancelado e saiu da lista de compras. '
                       'Reabra o ticket para ele voltar.')
    except Exception as e:
        print(f'[regear] cancelar ao fechar {channel.id}: {e!r}', file=sys.stderr)


async def ao_reabrir_ticket(channel, guild, quem):
    """Ticket reaberto: o pedido cancelado ao fechar volta como estava (BUG-R1)."""
    try:
        r = await database.run_db(restaurar_por_canal, channel.id)
    except Exception as e:
        print(f'[regear] devolver pedido ao reabrir {channel.id}: {e!r}', file=sys.stderr)
        await channel.send('⚠️ O ticket foi reaberto, mas não consegui devolver o pedido de regear. '
                           'Avise a staff.')
        return
    if not r:
        return
    pid, status, presas = r
    texto = f'↩️ O pedido de regear #{pid} voltou para **{status}**.'
    if presas:
        texto += (f'\n⚠️ {presas} morte(s) deste pedido entraram em outro pedido enquanto o ticket '
                  'estava fechado e ficaram fora deste. '
                  + ('A staff precisa conferir e aprovar de novo.' if status == 'enviado'
                     else 'Confira o pedido antes de enviar.'))
    await channel.send(texto, allowed_mentions=SEM_MENCOES)
    await atualizar_carrinho(channel, pid)
    pedir_lista(guild)
    await log_channel(guild, f'↩️ **{quem}** reabriu {channel.mention}: o pedido de regear #{pid} '
                             f'voltou para **{status}**.')


# ── Botões persistentes do pedido ─────────────────────────────────────────────

async def tem_print(channel, limite=200):
    """Alguém (fora o bot) já mandou imagem no ticket?"""
    async for m in channel.history(limit=limite):
        if getattr(m.author, 'bot', False):
            continue
        for a in m.attachments:
            tipo = (a.content_type or '').lower()
            nome = (a.filename or '').lower()
            if tipo.startswith('image/') or nome.endswith(('.png', '.jpg', '.jpeg', '.webp', '.gif')):
                return True
    return False


def e_staff(member):
    return has_permission(member, 'regear')


def e_lider(member):
    return config.ROLES['lider'] in {c.name for c in getattr(member, 'roles', None) or []}


SO_REGEAR = '❌ Só Líder, Vice Líder ou o cargo **Regear** podem fazer isso. Peça para um deles.'
OUTRA_BUILD = ' Escolha outra build, ou **Outra** para digitar a sua.'
JA_ENVIADO = ('❌ O pedido já foi enviado e não dá mais para mudar. Se faltou algo, fale com a staff aqui no '
              'ticket: se ela recusar, você corrige e envia de novo.')


def checar_acesso(acao, pedido, user):
    """Texto do erro, ou None se quem clicou pode fazer a ação agora."""
    if not pedido:
        return '❌ Pedido não encontrado. Abra outro ticket de regear ou fale com a staff.'
    staff = e_staff(user)
    if acao in DA_STAFF and not staff:
        return SO_REGEAR
    # Quem pede não aprova nem paga o próprio regear (SEG-11, revisão de 12/2026).
    # O Líder fica de fora: ele já mexe em tudo da guild, a trava só atrapalharia.
    if acao in ('aprovar', 'pago') and str(user.id) == pedido['discord_id'] and not e_lider(user):
        return ('❌ Você não pode aprovar nem pagar o seu próprio pedido. '
                'Peça para outra pessoa da staff de regear.')
    if acao in DO_PLAYER and not (staff or str(user.id) == pedido['discord_id']):
        return '❌ Esse pedido não é seu. Para pedir o seu regear, abra um ticket no painel de regear.'
    if acao not in botoes_do_status(pedido['status']):
        return 'ℹ️ O pedido mudou de estado: ' + STATUS_TXT.get(pedido['status'], pedido['status'])
    return None


class RegearBotao(discord.ui.DynamicItem[discord.ui.Button],
                  template=r'xnm:rg:(?P<acao>[a-z]+):(?P<pid>[0-9]+)'):
    def __init__(self, acao, pid):
        rotulo, estilo = ACOES[acao]
        super().__init__(discord.ui.Button(label=rotulo, style=estilo,
                                           custom_id=f'xnm:rg:{acao}:{pid}'))
        self.acao, self.pid = acao, pid

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match['acao'], int(match['pid']))

    async def callback(self, interaction: discord.Interaction):
        try:
            await self._executar(interaction)
        except Exception as e:
            print(f'[regear] {self.acao} #{self.pid}: {e!r}', file=sys.stderr)
            await log_channel(interaction.guild, f'⚠️ Erro no regear `{self.acao}` #{self.pid}: {e!r}')
            msg = '❌ Ocorreu um erro inesperado. Avise a liderança.'
            with sem_derrubar('regear: resposta'):
                if interaction.response.is_done():
                    await interaction.followup.send(msg, ephemeral=True)
                else:
                    await interaction.response.send_message(msg, ephemeral=True)

    async def _executar(self, interaction):
        if self.acao not in ACOES:
            return
        # Modal tem que ser a PRIMEIRA resposta, e o Discord desiste em 3s: abre
        # já, sem consultar nada. A checagem de dono/estado acontece no envio.
        if self.acao == 'trash':
            await interaction.response.send_modal(TrashModal(self.pid))
            return
        if self.acao == 'recusar':
            if not e_staff(interaction.user):
                await interaction.response.send_message(SO_REGEAR, ephemeral=True)
                return
            await interaction.response.send_modal(RecusarModal(self.pid))
            return
        # O resto consulta o banco: responde antes.
        await interaction.response.defer(ephemeral=True)
        pedido = await database.run_db(get_pedido, self.pid)
        erro = checar_acesso(self.acao, pedido, interaction.user)
        if erro:
            await interaction.followup.send(erro, ephemeral=True)
            if pedido:
                await atualizar_carrinho(interaction.channel, self.pid)
            return
        await getattr(self, '_' + self.acao)(interaction, pedido)  # já deferida

    # Daqui até o fim da classe: chamadas por _executar, que JÁ deferiu.
    # player ─────────────────────────────────────────────────────────────────
    async def _build(self, deferida, pedido):
        salvo = await database.run_db(database.get_config, COMPS_KEY)
        builds = so_comps_liberadas(await database.run_db(get_builds), salvo)
        await deferida.followup.send('Escolha a composição (ou **Outra** pra digitar a build):',
                                        view=EscolherComp(self.pid, builds), ephemeral=True)

    async def _remover(self, deferida, pedido):
        itens = await database.run_db(get_itens, self.pid)
        if not itens:
            await deferida.followup.send('ℹ️ Não há nada pra remover.', ephemeral=True)
            return
        await deferida.followup.send('O que remover?', view=RemoverView(self.pid, itens), ephemeral=True)

    async def _enviar(self, deferida, pedido):
        itens = await database.run_db(get_itens, self.pid)
        if not itens:
            await deferida.followup.send('❌ Adicione pelo menos um item antes de enviar.', ephemeral=True)
            return
        # Sem a API, o print é a única prova da morte: sem ele não envia.
        if not await tem_print(deferida.channel):
            await deferida.followup.send(
                '📸 Antes de enviar, **mande o print da morte aqui no ticket** (a imagem que mostra '
                'o que você estava usando). Depois clique em Enviar de novo.', ephemeral=True)
            return
        if await database.run_db(enviar, self.pid):
            await deferida.channel.send('📨 Pedido enviado. A staff de regear vai analisar.',
                                           allowed_mentions=SEM_MENCOES)
        await atualizar_carrinho(deferida.channel, self.pid)

    # staff ──────────────────────────────────────────────────────────────────
    async def _aprovar(self, deferida, pedido):
        itens = await database.run_db(get_itens, self.pid)
        compras = await calcular_compras(itens)
        if not await database.run_db(aprovar, self.pid, deferida.user.display_name, compras):
            await deferida.followup.send('ℹ️ Esse pedido já foi decidido por outra pessoa.', ephemeral=True)
            return
        await avisar_aprovado(deferida.channel, deferida.guild, pedido, deferida.user.display_name)

    async def _pago(self, deferida, pedido):
        if not await database.run_db(pagar, self.pid, deferida.user.display_name):
            await deferida.followup.send('ℹ️ Esse pedido já foi marcado como pago.', ephemeral=True)
            return
        await avisar_pago(deferida.channel, deferida.guild, pedido, deferida.user.display_name)


async def avisar_aprovado(channel, guild, pedido, quem, lista=True):
    """Tudo que acontece no Discord quando um regear é aprovado — pelo botão do ticket ou
    pela fila do site. lista=False: quem chama redesenha a lista uma vez no fim."""
    await atualizar_carrinho(channel, pedido['id'])
    if lista:
        pedir_lista(guild)
    # Avisa o player (antes só recusa e pagamento chamavam ele).
    await channel.send(
        f'✅ <@{pedido["discord_id"]}>, seu regear foi **aprovado** por '
        f'**{quem}**! Assim que o pagador colocar no baú, você é avisado.',
        allowed_mentions=discord.AllowedMentions(users=True, everyone=False, roles=False))
    membro = guild.get_member(int(pedido['discord_id']))
    if membro:
        # DM fechada: o aviso no ticket basta.
        with sem_derrubar('regear aprovado: DM', *DM_FECHADA):
            await membro.send('✅ Seu regear foi aprovado! Assim que estiver no baú da ilha, '
                              'você recebe outro aviso.')
    await log_channel(guild, f'🛡️ Regear #{pedido["id"]} de **{pedido["username"]}** aprovado por **{quem}**.')


async def avisar_pago(channel, guild, pedido, quem, lista=True):
    """Tudo que acontece no Discord quando um regear é pago — pelo botão do
    ticket ou pelo site (Gestão → Regear, que marca 'pagando' e o bot conclui).
    lista=False: quem chama redesenha a lista uma vez no fim (laço dos pagos)."""
    pid = pedido['id']
    await atualizar_carrinho(channel, pid)
    if lista:
        pedir_lista(guild)
    await channel.send(
        f'💰 <@{pedido["discord_id"]}>, seu regear está **{LOCAL_BAU}**! '
        'O ticket foi fechado — o histórico continua aqui.',
        allowed_mentions=discord.AllowedMentions(users=True, everyone=False, roles=False))
    membro = guild.get_member(int(pedido['discord_id']))
    if membro:
        # DM fechada: o aviso no ticket já basta.
        with sem_derrubar('regear pago: DM', *DM_FECHADA):
            await membro.send('💰 Seu regear foi pago e está ' + LOCAL_BAU + '.')
    await log_channel(guild, f'💰 Regear #{pid} de **{pedido["username"]}** pago por **{quem}**.')
    # Pago fecha o ticket sozinho (liderança, 17/11): sem esperar o player.
    from tickets import arquivar_ticket
    await arquivar_ticket(channel, guild)


async def avisar_pago_sem_ticket(guild, pedido, quem, lista=True):
    """Pago no site de um pedido cujo ticket não existe mais (devolvido sem
    ticket, 24/11): o aviso que iria no ticket vai pro canal de logs, e o
    player recebe a DM como sempre."""
    if lista:
        pedir_lista(guild)
    membro = guild.get_member(int(pedido['discord_id'])) if str(pedido['discord_id']).isdigit() else None
    if membro:
        # DM fechada: fica o registro no canal de logs.
        with sem_derrubar('regear pago: DM', *DM_FECHADA):
            await membro.send('💰 Seu regear foi pago e está ' + LOCAL_BAU + '.')
    await log_channel(guild, f'💰 Regear #{pedido["id"]} de **{pedido["username"]}** pago por **{quem}** '
                             '(sem ticket: o ticket tinha sido apagado).')


# ── Telas temporárias (só quem clicou vê) ─────────────────────────────────────

class EscolherComp(LoggedView):
    def __init__(self, pid, builds):
        super().__init__(timeout=600)
        self.pid, self.builds = pid, builds
        self.comps = list(dict.fromkeys(b['category'] for b in builds))[:24]
        opts = [discord.SelectOption(label=cortar(c, 100), value=str(i)) for i, c in enumerate(self.comps)]
        opts.append(discord.SelectOption(label='Outra — digitar a build', value='outra',
                                         description='Build fora das composições da lista'))
        sel = discord.ui.Select(placeholder='Composição', options=opts)
        sel.callback = self._escolheu
        self.add_item(sel)

    async def _escolheu(self, interaction):
        if interaction.data['values'][0] == 'outra':
            await interaction.response.send_modal(BuildLivreModal(self.pid))
            return
        comp = self.comps[int(interaction.data['values'][0])]
        daqui = [b for b in self.builds if b['category'] == comp]
        if len(classes_presentes(daqui)) > 1:
            await interaction.response.edit_message(content=f'**{comp}** — qual classe?',
                                                    view=EscolherClasse(self.pid, comp, daqui))
            return
        v = EscolherBuild(self.pid, comp, daqui)
        await interaction.response.edit_message(content=v.texto(), view=v)


# Mesma classificação do site (db.FUNCOES); build sem classe vai pra "Outras".
CLASSES = (('tank', '🛡️ Tank'), ('healer', '💚 Healer'), ('dps', '⚔️ DPS'), ('suporte', '✨ Suporte'))
SEM_CLASSE = ('', '❔ Outras')


def classes_presentes(builds):
    """[(chave, rótulo)] das classes que têm build, na ordem Tank, Healer, DPS, Suporte."""
    tem = {b.get('funcao') or '' for b in builds}
    conhecidas = {c for c, _ in CLASSES}
    saida = [c for c in CLASSES if c[0] in tem]
    if tem - conhecidas:
        saida.append(SEM_CLASSE)
    return saida


class EscolherClasse(LoggedView):
    def __init__(self, pid, comp, builds):
        super().__init__(timeout=600)
        self.pid, self.comp, self.builds = pid, comp, builds
        conhecidas = {c for c, _ in CLASSES}
        opts = []
        for chave, rotulo in classes_presentes(builds):
            n = sum(1 for b in builds if (b.get('funcao') in conhecidas and b['funcao'] == chave)
                    or (chave == '' and b.get('funcao') not in conhecidas))
            opts.append(discord.SelectOption(label=f'{rotulo} ({n})', value=chave or '-'))
        sel = discord.ui.Select(placeholder='Classe', options=opts)
        sel.callback = self._escolheu
        self.add_item(sel)

    async def _escolheu(self, interaction):
        chave = interaction.data['values'][0]
        conhecidas = {c for c, _ in CLASSES}
        if chave == '-':
            daqui = [b for b in self.builds if b.get('funcao') not in conhecidas]
            rotulo = SEM_CLASSE[1]
        else:
            daqui = [b for b in self.builds if b.get('funcao') == chave]
            rotulo = dict(CLASSES)[chave]
        v = EscolherBuild(self.pid, f'{self.comp} · {rotulo}', daqui)
        await interaction.response.edit_message(content=v.texto(), view=v)


POR_PAGINA = 23   # o Discord aceita 25 opções; sobram 2 pra "Anteriores" e "Mais"


def pagina_de_builds(builds, pagina):
    """(builds desta página, tem anterior, tem próxima)."""
    ini = pagina * POR_PAGINA
    return builds[ini:ini + POR_PAGINA], pagina > 0, ini + POR_PAGINA < len(builds)


class EscolherBuild(LoggedView):
    def __init__(self, pid, comp, builds, pagina=0):
        super().__init__(timeout=600)
        self.pid, self.comp, self.builds, self.pagina = pid, comp, builds, pagina
        daqui, ant, prox = pagina_de_builds(builds, pagina)
        opts = [discord.SelectOption(label=cortar(b['name'], 100), value=str(b['id'])) for b in daqui]
        if ant:
            opts.insert(0, discord.SelectOption(label='⬅️ Builds anteriores', value='ant'))
        if prox:
            opts.append(discord.SelectOption(label='➡️ Mais builds', value='prox'))
        sel = discord.ui.Select(placeholder='Build', options=opts)
        sel.callback = self._escolheu
        self.add_item(sel)

    def texto(self):
        total = len(self.builds)
        if total <= POR_PAGINA:
            return f'Build de **{self.comp}**:'
        ini = self.pagina * POR_PAGINA
        return f'Build de **{self.comp}** ({ini + 1}–{min(ini + POR_PAGINA, total)} de {total}):'

    async def _escolheu(self, interaction):
        valor = interaction.data['values'][0]
        if valor in ('ant', 'prox'):
            v = EscolherBuild(self.pid, self.comp, self.builds, self.pagina + (1 if valor == 'prox' else -1))
            await interaction.response.edit_message(content=v.texto(), view=v)
            return
        await interaction.response.edit_message(content='Tier da build:',
                                                view=EscolherTier(self.pid, int(valor)))


class EscolherTier(LoggedView):
    def __init__(self, pid, build_id):
        super().__init__(timeout=600)
        self.pid, self.build_id = pid, build_id
        opts = [discord.SelectOption(label=fmt_tier(t, e), value=fmt_tier(t, e)) for t, e in TIERS_BUILD]
        opts.append(discord.SelectOption(label='8.0 + upgrade', value=UPGRADE,
                                         description='Tank/suporte: armadura 8.1 · DPS/healer: arma 8.1'))
        sel = discord.ui.Select(placeholder='Tier da build', options=opts)
        sel.callback = self._escolheu
        self.add_item(sel)

    async def _escolheu(self, interaction):
        valor = interaction.data['values'][0]
        upgrade = valor == UPGRADE
        tier, enc = (8, 0) if upgrade else (int(x) for x in valor.split('.'))
        await interaction.response.defer()
        await interaction.edit_original_response(content='⏳ Adicionando…', view=None)
        texto = await adicionar_build(interaction, self.pid, tier, enc, build_id=self.build_id, upgrade=upgrade)
        await interaction.edit_original_response(content=texto)


# Não consulta a API do Albion na hora: ela fica lenta por minutos e o player
# ficava preso em "Buscando suas mortes…" (16/11/2026). O item entra direto com
# o aviso abaixo e o bot confere depois, sozinho (ConferirMortes, 19/11): se a
# API cair, tenta de novo em minutos; se a morte ainda não aparece (a API às
# vezes atrasa), tenta de novo 12 h depois.
NAO_CONFERIDO = 'Não conferido pela API — conferir pelo print'
CONFERIDO = 'Conferido pela API ✅'
NAO_ACHOU_API = 'Morte não achada na API (tentou de novo após 12 h) — conferir pelo print'
SEM_REGISTRO = ('Personagem sem registro, conferir pelo print. Com /albion_register '
                '(ou /registrar, pela staff) o bot confere a morte sozinho')
# O que a conferência diz é sempre uma linha só, a primeira dos avisos.
DA_CONFERENCIA = (NAO_CONFERIDO, SEM_REGISTRO, NAO_ACHOU_API, CONFERIDO)
GAMEINFO = 'https://gameinfo.albiononline.com/api/gameinfo'
BRT = timezone(timedelta(hours=-3))
RETENTAR_API_FORA = 10        # minutos
RETENTAR_NAO_ACHOU = 12 * 60  # minutos
RETENTAR_SEM_VINCULO = 60     # minutos: a pessoa pode ser registrada nesse meio-tempo
JANELA_MORTE_DIAS = 4         # a morte tem que ser até 4 dias antes do pedido
_ID_ITEM = re.compile(r'^T\d+_(.+?)(?:@\d+)?$')


def arma_base(item_id):
    """'T8_2H_HAMMER@3' -> '2H_HAMMER' (tier e encantamento não importam pra conferir)."""
    m = _ID_ITEM.match(item_id or '')
    return m.group(1) if m else ''


def quando_da_morte(m):
    """'2026-11-19T01:02:03.1234567Z' -> datetime UTC (a API manda 7 casas, que o Python não lê)."""
    t = (m or {}).get('TimeStamp') or ''
    try:
        return datetime.strptime(t[:19], '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def escolher_morte(mortes, arma, desde, ate, usadas):
    """A morte mais recente, livre, dentro da janela e com a mesma arma da build."""
    if not arma:
        return None
    boas = []
    for m in mortes or []:
        eid = m.get('EventId')
        q = quando_da_morte(m)
        tipo = (((m.get('Victim') or {}).get('Equipment') or {}).get('MainHand') or {}).get('Type') or ''
        if eid and q and desde <= q <= ate and int(eid) not in usadas and arma_base(tipo) == arma:
            boas.append((q, m))
    return max(boas, key=lambda x: x[0])[1] if boas else None


def trocar_aviso(avisos, entra):
    """`entra` no lugar do que a conferência dizia antes; os outros avisos ficam."""
    linhas = [a for a in (avisos or '').splitlines() if a and a not in DA_CONFERENCIA]
    return '\n'.join([entra] + linhas)


def itens_para_conferir(limite=3):
    rows = _q("SELECT i.id, i.pedido_id, p.discord_id, p.channel_id, i.itens_json, p.created_at, "
              "i.conf_tentativas FROM regear_itens i JOIN regear_pedidos p ON p.id = i.pedido_id "
              "WHERE i.tipo = 'build' AND i.morte_id IS NULL "
              "AND i.conf_estado IN ('pendente', 'api_fora', 'aguardando') "
              "AND COALESCE(i.conf_proxima, NOW()) <= NOW() "
              "AND p.status IN ('montando', 'recusado', 'enviado', 'aprovado') "
              "ORDER BY i.conf_proxima NULLS FIRST, i.id LIMIT %s", (limite,), fetch='all') or []
    return [dict(zip(('id', 'pedido_id', 'discord_id', 'channel_id', 'itens_json', 'criado', 'tentativas'), r))
            for r in rows]


def marcar_conferencia(item_id, estado, minutos=None, tentativas=None, aviso=None):
    """Grava o resultado de uma tentativa. Sem `aviso`, o item continua "não conferido".

    True se o aviso mudou, e aí o pedido precisa ser redesenhado no ticket."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT avisos, conf_tentativas FROM regear_itens WHERE id=%s', (item_id,))
        r = c.fetchone()
        if not r:
            return False
        avisos = trocar_aviso(r[0], aviso or NAO_CONFERIDO)
        proxima = 'NULL' if minutos is None else "NOW() + make_interval(mins => %s::int)"
        params = (estado, avisos, r[1] if tentativas is None else tentativas) + \
            (() if minutos is None else (int(minutos),)) + (item_id,)
        c.execute("UPDATE regear_itens SET conf_estado=%s, avisos=%s, conf_tentativas=%s, "
                  "conf_proxima = " + proxima + " WHERE id=%s", params)
        conn.commit()
        return avisos != r[0]
    finally:
        database.release(conn)


def marcar_conferido(item_id, morte_id, info):
    """Liga a morte ao item. False se outra pedido já usou essa morte."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT avisos FROM regear_itens WHERE id=%s', (item_id,))
        r = c.fetchone()
        if not r:
            return False
        c.execute("UPDATE regear_itens SET morte_id=%s, morte_info=%s, avisos=%s, conf_estado='conferido', "
                  "conf_proxima=NULL WHERE id=%s AND morte_id IS NULL",
                  (morte_id, info, trocar_aviso(r[0], CONFERIDO), item_id))
        conn.commit()
        return c.rowcount > 0
    except Exception as e:
        conn.rollback()
        if database.violacao_de_unicidade(e):
            return False
        raise
    finally:
        database.release(conn)


def mortes_usadas(ids):
    ids = sorted({int(i) for i in ids if i})
    if not ids:
        return set()
    return {r[0] for r in _q('SELECT morte_id FROM regear_itens WHERE morte_id IN ('
                             + _lista_ph(len(ids)) + ')', tuple(ids), fetch='all') or []}


def buscar_mortes(nick):
    """(mortes, situação): situação é 'ok', 'api_fora', 'sem_jogador' ou 'sem_vinculo'."""
    from albion_register import _search_player
    if not nick:
        return [], 'sem_vinculo'
    jogador = _search_player(nick)
    if jogador is None:
        return [], 'api_fora'
    if jogador is False:
        return [], 'sem_jogador'
    mortes = _get_json(GAMEINFO + '/players/' + jogador['Id'] + '/deaths')
    if mortes is None:
        return [], 'api_fora'
    return mortes, 'ok'


_TIPO_ARMA = ('MAIN_', '2H_')


def texto_digitado(item):
    """Texto da build digitada pelo player, ou '' se a build é do site."""
    try:
        pecas = json.loads(item['itens_json'] or '[]')
    except ValueError:
        return ''
    return ' / '.join(p.get('nome') or '' for p in pecas if p.get('slot') == 'livre')


def arma_digitada(texto, buscar=None):
    """Arma no meio do que o player escreveu ('quebra reino / elmo de cavaleiro') -> base, ou ''."""
    buscar = buscar or _buscar_no_catalogo
    for bruto in pecas_digitadas(texto):
        peca, _, _ = peca_e_tier(bruto, 7, 0)
        uid = buscar(peca) if len(peca) >= 3 else None
        base = arma_base(uid)
        if base.startswith(_TIPO_ARMA):
            return base
    return ''


def conferir_um(item, mortes, situacao, usadas, agora, arma=None):
    """Decide o que fazer com um item. Devolve ('conferido', morte) ou (estado, minutos, aviso, tentativas).

    Confere só pela arma (19/11): da build do site, ou a que o player digitou
    (quem chama passa `arma` já procurada no catálogo)."""
    if arma is None:
        try:
            pecas = json.loads(item['itens_json'] or '[]')
        except ValueError:
            pecas = []
        arma = next((arma_base(p.get('item_id')) for p in pecas
                     if p.get('slot') == 'main_hand' and p.get('item_id')), '')
    if not arma:
        return ('sem_arma', None, None, item['tentativas'])          # nenhuma arma pra comparar: só pelo print
    if situacao == 'api_fora':
        return ('api_fora', RETENTAR_API_FORA, None, item['tentativas'])
    if situacao == 'sem_vinculo':
        # O registro não diz qual é o personagem: a staff confere pelo print, e o ticket
        # diz por quê e como resolver (V3-11). Antes ficava calado para sempre.
        return ('aguardando', RETENTAR_SEM_VINCULO, SEM_REGISTRO, item['tentativas'])
    if situacao == 'sem_jogador':
        return ('sem_jogador', None, None, item['tentativas'])
    criado = item['criado']
    criado = criado if criado.tzinfo else criado.replace(tzinfo=timezone.utc)
    morte = escolher_morte(mortes, arma, criado - timedelta(days=JANELA_MORTE_DIAS),
                           max(agora, criado), usadas)
    if morte:
        return ('conferido', morte)
    if (item['tentativas'] or 0) < 1:
        return ('aguardando', RETENTAR_NAO_ACHOU, None, 1)            # a API às vezes atrasa: 12 h
    return ('nao_achou', None, NAO_ACHOU_API, (item['tentativas'] or 0) + 1)


async def adicionar_build(deferida, pid, tier, enc, build_id=None, livre=None, upgrade=False):
    """Põe a build no pedido (quem chama já deferiu). Devolve o texto pra mostrar a quem pediu."""
    avisos = [NAO_CONFERIDO]
    sem_upgrade = ''
    if livre:
        # Build fora das composições: vai como texto, a staff compra lendo.
        nome = 'digitada'
        itens = [{'slot': 'livre', 'rotulo': 'Build', 'item_id': '', 'nome': livre}]
        avisos.append('build digitada pelo player — conferir os itens')
    else:
        build = await database.run_db(get_build, build_id)
        if not build:
            return '❌ Essa build não existe mais no site.' + OUTRA_BUILD
        nome = build['name']
        itens = itens_da_build(build['items_json'], tier, enc)
        if not itens:
            return ('❌ Essa build não tem arma, off-hand, elmo, peito nem bota cadastrados no site.'
                    + OUTRA_BUILD)
        if upgrade:
            itens, extra = aplicar_upgrade(itens, build.get('funcao', ''))
            if extra:
                nome += ' (' + extra + ')'
            else:
                # Antes entrava 8.0 comum, calado (BUG-R7, revisão de dezembro).
                sem_upgrade = peca_do_upgrade(build.get('funcao', ''))[1]
                avisos.append(f'upgrade pedido, mas a build não tem {sem_upgrade} no site — conferir o tier')
        nomes = await database.run_db(nomes_pt, [i['item_id'] for i in itens])
        for i in itens:
            i['nome'] = nomes.get(i['item_id']) or i['nome']
    r = await database.run_db(add_item, pid, 'build', 'Build ' + nome, tier, enc, 1, None, '', avisos, itens)
    if r == 'travado':
        return JA_ENVIADO
    await atualizar_carrinho(deferida.channel, pid)
    aviso = (f'\n⚠️ Esta build não tem {sem_upgrade} no site, então o upgrade (8.1) não entrou. '
             'A staff confere o tier pelo print: confira se ele mostra o upgrade.') if sem_upgrade else ''
    return (f'✅ **{nome} {fmt_tier(tier, enc)}** adicionada. '
            '**Mande o print da morte aqui no ticket** pra staff conferir.' + aviso)


class BuildLivreModal(LoggedModal, title='Build digitada'):
    build = discord.ui.TextInput(
        label='Build (arma, off-hand, elmo, peito, bota)', style=discord.TextStyle.paragraph,
        placeholder='Ex.: Martelo Pesado / Escudo / Elmo de Guardião / Armadura de Guardião / Botas de Soldado',
        max_length=400)
    tier = discord.ui.TextInput(label='Tier (6.0, 7.0, 8.0 ou 8.1)', placeholder='Ex.: 7.0', max_length=5)

    def __init__(self, pid):
        super().__init__()
        self.pid = pid

    async def on_submit(self, interaction):
        tt = parse_tier(self.tier.value)
        if tt not in TIERS_BUILD:
            await interaction.response.send_message(
                '❌ Tier de build tem que ser ' + TIERS_BUILD_TXT + '. Digite um deles e tente de novo.',
                ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        erro = checar_acesso('build', await database.run_db(get_pedido, self.pid), interaction.user)
        if erro:
            await interaction.followup.send(erro, ephemeral=True)
            return
        texto = await adicionar_build(interaction, self.pid, tt[0], tt[1], livre=self.build.value.strip())
        await interaction.followup.send(texto, ephemeral=True)


class TrashModal(LoggedModal, title='Item trashado'):
    item = discord.ui.TextInput(label='Qual item?', placeholder='Ex.: Bota de Soldado', max_length=80)
    tier = discord.ui.TextInput(label='Tier', placeholder='Ex.: 7.1', max_length=5)
    qtd = discord.ui.TextInput(label='Quantidade', default='1', max_length=2)

    def __init__(self, pid):
        super().__init__()
        self.pid = pid

    async def on_submit(self, interaction):
        tt = parse_tier(self.tier.value)
        if not tt:
            await interaction.response.send_message('❌ Tier inválido. Use algo como 7.0 ou 6.1.', ephemeral=True)
            return
        try:
            qtd = max(1, min(20, int(self.qtd.value)))
        except ValueError:
            await interaction.response.send_message(
                '❌ Quantidade inválida. Digite só o número, de 1 a 20.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        erro = checar_acesso('trash', await database.run_db(get_pedido, self.pid), interaction.user)
        if erro:
            await interaction.followup.send(erro, ephemeral=True)
            return
        from market import _search_items
        achados = await database.run_db(_search_items, self.item.value, 40) or []   # banco fora: vai como texto
        escolha = escolher_item(self.item.value, [r for r in achados if partes(r[0])])
        if escolha[0] == 'ambiguo':
            # Antes escolhia sozinho o de nome mais curto (BUG-R2, revisão de dezembro).
            await interaction.followup.send(
                f'❌ **{self.item.value.strip()}** serve para mais de um item: '
                + ', '.join(escolha[1][:6]) + ('…' if len(escolha[1]) > 6 else '')
                + '. Escreva o nome completo do que você perdeu.', ephemeral=True)
            return
        base = escolha[1]
        if base and fora_do_regear(base):
            # Antes entrava como item normal (BUG-R4, revisão de dezembro).
            await interaction.followup.send(
                f'❌ **{self.item.value.strip()}** não entra no regear: só arma, off-hand, elmo, peito '
                'e bota. Capa, bolsa, comida, poção e montaria ficam por conta de cada um. '
                'Se era outro item, escreva o nome completo dele.', ephemeral=True)
            return
        if base:
            iid = no_tier(base, *tt)
            nome = (await database.run_db(nomes_pt, [iid])).get(iid) or self.item.value.strip()
        else:
            iid, nome = '', self.item.value.strip()
        itens = [{'slot': 'trash', 'rotulo': 'Item', 'item_id': iid, 'nome': nome}]
        avisos = [] if iid else ['item não achado no catálogo — conferir pelo nome']
        r = await database.run_db(add_item, self.pid, 'trash', 'Trash: ' + nome, tt[0], tt[1],
                                  qtd, None, '', avisos, itens)
        if r == 'travado':
            await interaction.followup.send(JA_ENVIADO, ephemeral=True)
            return
        await interaction.followup.send(
            f'✅ **{nome} {fmt_tier(*tt)} ×{qtd}** adicionado. **Mande o print aqui no ticket.**',
            ephemeral=True)
        await atualizar_carrinho(interaction.channel, self.pid)


class RemoverView(LoggedView):
    def __init__(self, pid, itens):
        super().__init__(timeout=300)
        self.pid = pid
        sel = discord.ui.Select(placeholder='Item', options=[
            discord.SelectOption(label=cortar(f'{n}. {it["titulo"]} {fmt_tier(it["tier"], it["enc"])}', 100),
                                 value=str(it['id']))
            for n, it in enumerate(itens[:25], 1)])
        sel.callback = self._escolheu
        self.add_item(sel)

    async def _escolheu(self, interaction):
        await interaction.response.defer()
        ok = await database.run_db(remover_item, self.pid, int(interaction.data['values'][0]))
        await interaction.edit_original_response(
            content='🗑️ Removido.' if ok else '❌ Não removi: o pedido já foi enviado ou o item já tinha saído. '
                                              'Confira a lista do pedido.', view=None)
        await atualizar_carrinho(interaction.channel, self.pid)


class RecusarModal(LoggedModal, title='Recusar regear'):
    motivo = discord.ui.TextInput(label='Motivo (o player vai ver)', style=discord.TextStyle.paragraph,
                                  max_length=300)

    def __init__(self, pid):
        super().__init__()
        self.pid = pid

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True)
        pedido = await database.run_db(get_pedido, self.pid)
        erro = checar_acesso('recusar', pedido, interaction.user)
        if erro:
            await interaction.followup.send(erro, ephemeral=True)
            return
        if not await database.run_db(recusar, self.pid, self.motivo.value):
            await interaction.followup.send('ℹ️ Esse pedido já foi decidido por outra pessoa.', ephemeral=True)
            return
        self.pedido = pedido
        pedir_lista(interaction.guild)
        await atualizar_carrinho(interaction.channel, self.pid)
        await interaction.followup.send('Recusado.', ephemeral=True)
        await interaction.channel.send(
            f'❌ <@{self.pedido["discord_id"]}>, seu pedido foi recusado por '
            f'**{interaction.user.display_name}**.\n**Motivo:** {self.motivo.value}\n'
            'Você pode corrigir e enviar de novo.',
            allowed_mentions=discord.AllowedMentions(users=True, everyone=False, roles=False))
        await log_channel(interaction.guild,
                          f'🛡️ Regear #{self.pid} de **{self.pedido["username"]}** recusado por '
                          f'**{interaction.user.display_name}**: {self.motivo.value}')


# ── Cog ───────────────────────────────────────────────────────────────────────

class RegearCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        bot.add_dynamic_items(RegearBotao)

        self._tabelas_ok = False
        self._ja_logados = set()
        self._editado_visto = None

    async def _garantir_tabelas(self):
        if self._tabelas_ok:
            return
        try:
            await database.run_db(init_tabelas)
            self._tabelas_ok = True
        except Exception as e:
            print(f'[regear] tabelas não criadas: {e!r}', file=sys.stderr)

    async def cog_load(self):
        await self._garantir_tabelas()
        try:
            for aviso in await database.run_db(corrigir_slots_salvos):
                print('[regear] slot: ' + aviso)
        except Exception as e:
            print(f'[regear] conferência de slots falhou: {e!r}', file=sys.stderr)
        self.pagos_no_site.start()
        self.conferir_mortes.start()

    async def cog_unload(self):
        self.pagos_no_site.cancel()
        self.conferir_mortes.cancel()

    @tasks.loop(minutes=2)
    async def conferir_mortes(self):
        """Confere na API do Albion a morte de cada build postada (19/11/2026).

        Laço separado do pagos_no_site: a API pode levar minutos e não pode
        atrasar o "pago no site". API fora -> tenta de novo em 10 min; morte
        ainda não aparece -> tenta de novo em 12 h; depois disso fica o aviso
        pra staff conferir pelo print."""
        try:
            itens = await database.run_db(itens_para_conferir, 3)
            # O personagem vem do registro: pelo apelido, que a pessoa troca, valia
            # a morte de outro (SEG-12, revisão de dezembro).
            vinculos = await database.run_db(database.personagens_vinculados) if itens else {}
        except Exception as e:
            print(f'[regear] conferência de mortes: {e!r}', file=sys.stderr)
            return
        cache, mexidos, usadas_agora = {}, set(), set()
        for item in itens:
            nick = vinculos.get(str(item['discord_id']), '')
            if nick not in cache:
                cache[nick] = await asyncio.to_thread(buscar_mortes, nick)
            mortes, situacao = cache[nick]
            usadas = await database.run_db(mortes_usadas, [m.get('EventId') for m in mortes])
            # Build digitada: acha a arma no texto (catálogo); build do site: a arma dela.
            texto = texto_digitado(item)
            arma = await database.run_db(arma_digitada, texto) if texto else None
            r = conferir_um(item, mortes, situacao, usadas | usadas_agora, datetime.now(timezone.utc), arma)
            if texto and r[0] == 'sem_arma':
                r = ('sem_arma_dig',) + r[1:]   # final: o boot não põe de volta na fila
            try:
                if r[0] == 'conferido':
                    m = r[1]
                    q = quando_da_morte(m)
                    killer = (m.get('Killer') or {}).get('Name') or '?'
                    info = f"morte {q.astimezone(BRT).strftime('%d/%m %H:%M')} · morto por {killer}"
                    if await database.run_db(marcar_conferido, item['id'], int(m['EventId']), info):
                        usadas_agora.add(int(m['EventId']))
                        mudou = True
                    else:
                        # Outra build já usou essa morte: conta como não achada.
                        mudou = await database.run_db(marcar_conferencia, item['id'], 'aguardando',
                                                      RETENTAR_NAO_ACHOU, None, 1)
                        r = ('aguardando',)
                else:
                    estado, minutos, aviso, tent = r
                    mudou = await database.run_db(marcar_conferencia, item['id'], estado, minutos, tent, aviso)
                print(f"[regear] conferência item {item['id']} ({nick or 'sem vínculo no registro'}): {r[0]}")
                if mudou:
                    mexidos.add((item['channel_id'], item['pedido_id']))
            except Exception as e:
                print(f"[regear] conferência item {item['id']}: {e!r}", file=sys.stderr)
        for canal_id, pid in mexidos:
            canal = self.bot.get_channel(int(canal_id)) if str(canal_id).isdigit() else None
            if canal is not None:
                await atualizar_carrinho(canal, pid)

    @conferir_mortes.before_loop
    async def _esperar_bot_conferir(self):
        await self.bot.wait_until_ready()

    @tasks.loop(seconds=20)
    async def pagos_no_site(self):
        """Conclui no Discord o que foi marcado como pago no site, e tira da
        lista os pedidos cujo ticket foi fechado ou apagado."""
        await self._limpar_orfaos()
        await self._editados_no_site()
        await self._aprovados_no_site()
        if self.pagos_no_site.current_loop % 30 == 0:     # a cada ~10 min
            await self._tickets_parados()
        if self.pagos_no_site.current_loop % 15 == 0:     # a cada ~5 min
            # Na 1ª volta (boot) refaz a lista mesmo sem mudança: ela pode ter
            # ficado velha enquanto o bot estava fora.
            await self._resolver_digitados(forcar=self.pagos_no_site.current_loop == 0)
        try:
            pedidos = await database.run_db(concluir_pagos_pelo_site)
        except Exception as e:
            print(f'[regear] pagos pelo site: {e!r}', file=sys.stderr)
            return
        for pedido in pedidos:
            canal = self.bot.get_channel(int(pedido['channel_id']))                 if str(pedido['channel_id']).isdigit() else None
            if canal is None:
                # Ticket apagado (pedido devolvido sem ticket): avisa no canal de
                # logs e por DM. Antes só ia pro print e ninguém ficava sabendo.
                print(f'[regear] pedido #{pedido["id"]} pago no site, sem ticket: aviso no canal de logs')
                for g in self.bot.guilds:
                    try:
                        await avisar_pago_sem_ticket(g, pedido, (pedido['pago_por'] or 'site') + ' (site)',
                                                     lista=False)
                    except Exception as e:
                        print(f'[regear] aviso do pedido #{pedido["id"]} sem ticket: {e!r}', file=sys.stderr)
                continue
            try:
                await avisar_pago(canal, canal.guild, pedido, (pedido['pago_por'] or 'site') + ' (site)',
                                  lista=False)
            except Exception as e:
                print(f'[regear] aviso do pedido #{pedido["id"]} pago no site: {e!r}', file=sys.stderr)
        if pedidos:
            # Uma vez só, no fim da volta (antes era uma edição por pedido pago).
            for g in self.bot.guilds:
                pedir_lista(g)

    async def _aprovados_no_site(self):
        """Conclui o que foi aprovado na fila do site (28/12/2026). O que der errado fica
        marcado, e a volta seguinte tenta de novo."""
        try:
            pedidos = await database.run_db(aprovados_pelo_site)
        except Exception as e:
            print(f'[regear] aprovados pelo site: {e!r}', file=sys.stderr)
            return
        aprovou = False
        for pedido, quem in pedidos:
            canal = self.bot.get_channel(int(pedido['channel_id']))
            if canal is None:
                continue        # ticket apagado: a limpeza de órfãos cancela o pedido
            try:
                compras = await calcular_compras(await database.run_db(get_itens, pedido['id']))
                if await database.run_db(aprovar, pedido['id'], quem, compras, True):
                    aprovou = True
                    await avisar_aprovado(canal, canal.guild, pedido, f'{quem} (site)', lista=False)
            except Exception as e:
                print(f'[regear] pedido #{pedido["id"]} aprovado no site: {e!r}', file=sys.stderr)
        if aprovou:
            for g in self.bot.guilds:
                pedir_lista(g)

    async def _editados_no_site(self):
        """Pedido editado no site (Gestão → Regear → Editar, 17/11): confere as
        peças digitadas no catálogo, refaz a lista de compras e o pedido que o
        player mandou no ticket. O site grava a hora da edição em EDITADO_KEY."""
        try:
            marca = await database.run_db(database.get_config, EDITADO_KEY)
        except Exception as e:
            print(f'[regear] edição no site: {e!r}', file=sys.stderr)
            return
        visto = getattr(self, '_editado_visto', None)
        primeira = visto is None
        if marca == visto:
            return
        self._editado_visto = marca
        if primeira:
            return                      # no boot a lista já é refeita
        try:
            await database.run_db(resolver_digitados)
        except Exception as e:
            print(f'[regear] peças digitadas (edição no site): {e!r}', file=sys.stderr)
        for g in self.bot.guilds:
            pedir_lista(g)
        try:
            abertos = await database.run_db(pedidos_aprovados)
        except Exception as e:
            print(f'[regear] pedidos aprovados (edição no site): {e!r}', file=sys.stderr)
            return
        for pid, canal_id in abertos:
            canal = self.bot.get_channel(int(canal_id)) if str(canal_id).isdigit() else None
            if canal is not None:
                await atualizar_carrinho(canal, pid)
        print(f'[regear] edição no site: lista e {len(abertos)} pedido(s) atualizados')

    async def _resolver_digitados(self, forcar=False):
        """Peças digitadas de pedidos aprovados -> itens do catálogo.

        Rodava só quando a lista era atualizada (aprovar/pagar): pedido aprovado
        antes dessa versão, ou numa hora em que o catálogo falhou, ficava como
        digitado até a próxima aprovação (17/11)."""
        try:
            mudou, nao_achados = await database.run_db(resolver_digitados)
        except Exception as e:
            print(f'[regear] peças digitadas: {e!r}', file=sys.stderr)
            return
        novos = [n for n in nao_achados if n not in self._ja_logados]
        if novos:
            self._ja_logados.update(novos)
            print('[regear] não achei no catálogo: ' + ' | '.join(novos[:30]))
        if mudou:
            print(f'[regear] {mudou} item(ns) com peça digitada resolvida(s)')
        if forcar:
            # Boot: refaz na hora e deixa uma cópia da lista no log.
            for g in self.bot.guilds:
                await atualizar_lista(g, logar=True)
        elif mudou:
            for g in self.bot.guilds:
                pedir_lista(g)

    async def _tickets_parados(self):
        """Pedido nunca enviado, ou recusado e não reenviado: lembra em 24h, fecha em 48h."""
        try:
            parados = await database.run_db(pedidos_parados)
        except Exception as e:
            print(f'[regear] tickets parados: {e!r}', file=sys.stderr)
            return
        from tickets import arquivar_ticket
        for pid, canal_id, discord_id, fechar, status in parados:
            canal = self.bot.get_channel(int(canal_id)) if str(canal_id).isdigit() else None
            if canal is None:
                continue   # canal sumiu: a limpeza de órfãos cuida
            recusado = status == 'recusado'
            try:
                if fechar:
                    parado = 'recusado sem ser reenviado' if recusado else 'sem ser enviado'
                    await canal.send(f'⏰ <@{discord_id}>, o pedido ficou {FECHAR_HORAS}h {parado} e '
                                     'o ticket foi fechado. Se ainda precisar do regear, abra outro.',
                                     allowed_mentions=discord.AllowedMentions(users=True, everyone=False,
                                                                              roles=False))
                    await arquivar_ticket(canal, canal.guild)
                    print(f'[regear] pedido #{pid} fechado por {FECHAR_HORAS}h {parado}')
                elif await database.run_db(marcar_lembrete, pid):
                    if recusado:
                        texto = ('seu pedido de regear foi **recusado** e ainda não foi reenviado. Corrija o '
                                 'que a staff pediu e clique em **📨 Enviar pedido**. Sem reenvio')
                    else:
                        texto = ('seu pedido de regear ainda **não foi enviado**. Mande o print e clique em '
                                 '**📨 Enviar pedido**. Sem envio')
                    await canal.send(f'⏰ <@{discord_id}>, {texto}, o ticket fecha sozinho em '
                                     f'{FECHAR_HORAS - LEMBRAR_HORAS}h.',
                                     allowed_mentions=discord.AllowedMentions(users=True, everyone=False,
                                                                              roles=False))
            except Exception as e:
                print(f'[regear] ticket parado #{pid}: {e!r}', file=sys.stderr)

    async def _limpar_orfaos(self):
        try:
            await database.run_db(desmarcar_sem_ticket_reaberto)
            pedidos = await database.run_db(pedidos_em_aberto)
            sumidos = set()
            for _, canal, aberto in pedidos:
                if not aberto or not str(canal).isdigit() or self.bot.get_channel(int(canal)):
                    continue
                # Fora do cache não é prova de que sumiu (reconexão): confirma.
                try:
                    await self.bot.fetch_channel(int(canal))
                except discord.NotFound:
                    sumidos.add(canal)
                except Exception:
                    pass   # na dúvida, não cancela
            mudou = False
            for canal in orfaos(pedidos, lambda c: c not in sumidos):
                if await database.run_db(cancelar_por_canal, canal):
                    mudou = True
                    print(f'[regear] pedido do canal {canal} cancelado: ticket fechado ou apagado')
            if mudou:
                for g in self.bot.guilds:
                    pedir_lista(g)
        except Exception as e:
            print(f'[regear] limpeza de pedidos sem ticket: {e!r}', file=sys.stderr)

    @pagos_no_site.before_loop
    async def _esperar_bot(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_ready(self):
        # Banco novo: o cog carrega antes do init_db criar `ticket_messages`, e o
        # seed acima falha. Tenta de novo depois.
        await self._garantir_tabelas()

    @app_commands.command(name='regear_lista',
                          description='[REGEAR] Posta aqui a lista de compras do regear (atualiza sozinha).')
    async def regear_lista(self, interaction: discord.Interaction):
        if not e_staff(interaction.user):
            await interaction.response.send_message(SO_REGEAR, ephemeral=True)
            return
        await interaction.response.defer()
        try:
            await database.run_db(resolver_digitados)
        except Exception as e:
            print(f'[regear] peças digitadas não resolvidas: {e!r}', file=sys.stderr)
        agregado = agregar(await database.run_db(linhas_aprovadas))
        msg = await interaction.followup.send(embed=embed_lista(agregado), wait=True)
        await database.run_db(database.set_config, LISTA_KEY, f'{msg.channel.id}:{msg.id}')


async def setup(bot):
    await bot.add_cog(RegearCog(bot))
