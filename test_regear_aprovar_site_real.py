"""Aprovação do regear pela fila do site (C-05, 28/12/2026), num Postgres de verdade.

O site só grava quem aprovou (aprovado_site) e o pedido segue 'enviado'. O laço de 20 s conclui:
preço das peças, lista de compras, aviso no ticket, DM e registro no canal de logs. A página está
no site (test_regear_fila.py e test_regear_fila_real.py).
Uso: python testes_banco.py test_regear_aprovar_site_real.py
"""
import asyncio
import json
import os
import sys
import types

if not os.environ.get('XNM_BANCO_DESCARTAVEL'):
    print('  (fora da testes_banco.py: pulado)')
    sys.exit(0)

import database
import regear as R

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


def sql(q, args=(), fetch=False):
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute(q, args)
        r = [list(x) for x in c.fetchall()] if fetch else None
        conn.commit()
        return r
    finally:
        database.release(conn)


def limpar():
    sql("DELETE FROM regear_itens WHERE pedido_id IN (SELECT id FROM regear_pedidos WHERE channel_id LIKE '9200%%')")
    sql("DELETE FROM regear_pedidos WHERE channel_id LIKE '9200%%'")
    sql("DELETE FROM tickets WHERE channel_id LIKE '9200%%'")


database.init_db()
R.init_tabelas()
limpar()
sql('ALTER TABLE regear_pedidos DROP COLUMN aprovado_site')
R.init_tabelas()
checar(sql("SELECT 1 FROM information_schema.columns WHERE table_name='regear_pedidos' AND column_name='aprovado_site'", fetch=True),
       'init_tabelas cria a coluna que o site grava')


def novo(n, marca='', itens='[{"slot": "main_hand", "item_id": "T8_2H_HAMMER", "nome": "Grande Martelo"}]'):
    """Pedido enviado, com o ticket aberto. n: 1 a 9."""
    canal = f'9200{n}'
    pid = R.criar_pedido(canal, f'880{n}', f'Player{n}')
    sql("INSERT INTO regear_itens (pedido_id, tipo, titulo, tier, enc, itens_json) VALUES (%s, 'build', 'Clap', 8, 0, %s)", (pid, itens))
    sql("INSERT INTO tickets (channel_id, discord_id, username, ticket_type, status) VALUES (%s, %s, 'x', 'regear', 'open')", (canal, f'880{n}'))
    R.enviar(pid)
    marcar(pid, marca)
    return pid


def marcar(pid, quem):
    sql('UPDATE regear_pedidos SET aprovado_site=%s WHERE id=%s', (quem, pid))


def estado(pid):
    """[status, quem aprovou, marca do site]"""
    return sql('SELECT status, aprovado_por, aprovado_site FROM regear_pedidos WHERE id=%s', (pid,), True)[0]


# ── Discord de mentira ──
tickets, dms, logs, carrinhos, listas = {}, [], [], [], []


class Canal:
    def __init__(self, cid):
        self.id, self.guild, self.quebrado = cid, guild, False

    async def send(self, texto=None, **kw):
        if self.quebrado:
            raise RuntimeError('Discord fora')
        tickets.setdefault(self.id, []).append((texto, kw.get('allowed_mentions')))


def membro(uid):
    async def send(texto):
        dms.append((uid, texto))
    return types.SimpleNamespace(send=send)


async def log_channel(guild, texto):
    logs.append(texto)


async def carrinho(canal, pid):
    carrinhos.append(pid)


precos = []


def precos_lymhurst(ids):
    precos.append(ids)
    if any('QUEBRA' in i for i in ids):
        raise RuntimeError('API de preços fora')
    return {'T7_2H_HAMMER@1': 100, 'T8_2H_HAMMER': 900}


guild = types.SimpleNamespace(id=1, get_member=membro)
canais = {92000 + n: Canal(92000 + n) for n in range(1, 10)}
R.log_channel, R.atualizar_carrinho, R.precos_lymhurst = log_channel, carrinho, precos_lymhurst
R.pedir_lista = lambda g: listas.append(g)
R.nomes_pt = lambda ids: {}      # o catálogo é tabela do site, que este banco não tem
cog = R.RegearCog.__new__(R.RegearCog)
cog.bot = types.SimpleNamespace(get_channel=canais.get, guilds=[guild])
cog._editado_visto, cog._ja_logados = '', set()
R.RegearCog.pagos_no_site._current_loop = 1      # volta comum, não a do boot


def volta():
    for x in (dms, logs, carrinhos, listas, precos):
        x.clear()
    tickets.clear()
    asyncio.run(R.RegearCog.pagos_no_site.coro(cog))


print('\n-- o laço conclui')
um, dois, tres = novo(1, 'Ana'), novo(2, 'Bia'), novo(3)
volta()
checar([estado(um), estado(dois)] == [['aprovado', 'Ana', ''], ['aprovado', 'Bia', '']], f'os marcados são aprovados, com o nome de quem aprovou ({estado(um)}, {estado(dois)})')
checar(estado(tres) == ['enviado', '', ''] and 92003 not in tickets, 'o que ninguém marcou continua esperando')
compra = json.loads(sql('SELECT compra_json FROM regear_itens WHERE pedido_id=%s', (um,), True)[0][0])
checar([c['item_id'] for c in compra] == ['T7_2H_HAMMER@1'], f'a lista de compra sai com o equivalente mais barato ({compra})')
texto, mencoes = tickets[92001][0]
checar('<@8801>' in texto and 'aprovado' in texto and 'Ana' in texto and mencoes.users is True and mencoes.everyone is False, f'avisa a pessoa no ticket ({texto})')
checar([uid for uid, _ in dms] == [8801, 8802], f'e por DM ({dms})')
checar(len(logs) == 2 and 'Player1' in logs[0] and 'Ana (site)' in logs[0], f'o canal de logs diz que foi pelo site ({logs})')
checar(carrinhos == [um, dois], 'o pedido no ticket é redesenhado (somem os botões de aprovar)')
checar(len(listas) == 1, f'e a lista de compras uma vez só, no fim ({len(listas)})')
volta()
checar(not (tickets or dms or logs or listas or precos), 'na volta seguinte, ninguém é avisado de novo, nem se procura o preço de quem só espera')

print('\n-- um problema não segura os outros')
quebrado, bom = novo(4, 'Ana', '[{"item_id": "T8_QUEBRA"}]'), novo(5, 'Ana')
volta()
checar(estado(bom)[0] == 'aprovado' and 92005 in tickets, 'preço de um falhou: o outro é aprovado')
checar(estado(quebrado) == ['enviado', '', 'Ana'], f'e o que falhou fica marcado, para tentar de novo ({estado(quebrado)})')
sql('UPDATE regear_itens SET itens_json=%s WHERE pedido_id=%s', ('[]', quebrado))
canais[92004].quebrado = True
seis = novo(6, 'Ana')
volta()
checar(estado(quebrado)[0] == 'aprovado' and estado(seis)[0] == 'aprovado' and 92006 in tickets, 'aviso de um não saiu: o seguinte sai')
canais[92009].quebrado = True
novo(9, 'Ana')
volta()
checar(len(listas) == 1, 'e a lista de compras é redesenhada, mesmo com só esse na volta')
sumido = novo(10, 'Ana')
volta()
checar(estado(sumido) == ['enviado', '', 'Ana'], f'ticket que o bot não enxerga: não aprova ninguém às cegas ({estado(sumido)})')

print('\n-- a marca só vale para o pedido que foi visto')
marcar(tres, 'Ana')
checar(R.recusar(tres, 'falta o print') and estado(tres) == ['recusado', '', ''], 'recusado no ticket: a marca some')
R.enviar(tres)
volta()
checar(estado(tres)[0] == 'enviado', 'corrigido e reenviado: espera uma aprovação nova')
marcar(tres, 'Ana')
R.cancelar_por_canal('92003')
R.restaurar_por_canal('92003')
checar(estado(tres) == ['enviado', '', ''], f'ticket fechado e reaberto: também ({estado(tres)})')
marcar(tres, 'Ana')
checar(R.aprovar(tres, 'Clara', {}) and estado(tres) == ['aprovado', 'Clara', ''], 'aprovado no ticket antes do laço: vale o do ticket')
volta()
checar(not tickets, 'e o laço não avisa de novo')
sete = novo(7, 'Ana')


def recusa_no_meio(ids):
    R.recusar(sete, 'print errado')
    R.enviar(sete)
    return {}


R.precos_lymhurst = recusa_no_meio
volta()
checar(estado(sete) == ['enviado', '', ''] and not tickets, f'recusado e reenviado enquanto o bot via o preço: não aprova ({estado(sete)})')

print('\n-- falha no banco não para o laço')
R.precos_lymhurst = precos_lymhurst
pago = novo(8)
sql("UPDATE regear_pedidos SET status='pagando', pago_por='Ana' WHERE id=%s", (pago,))
certo = R.aprovados_pelo_site


def fora():
    raise RuntimeError('banco fora')


R.aprovados_pelo_site = fora


async def avisar_pago(canal, *a, **kw):
    tickets[canal.id] = ['pago']


R.avisar_pago = avisar_pago
volta()
R.aprovados_pelo_site = certo
checar(estado(pago)[0] == 'pago' and tickets == {92008: ['pago']}, 'os pagos do site continuam saindo')

limpar()
print()
if falhas:
    print(f'{len(falhas)} FALHA(S)')
    sys.exit(1)
print('OK: a aprovação do site é concluída pelo bot, uma vez, e só do pedido que foi visto')
