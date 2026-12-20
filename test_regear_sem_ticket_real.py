"""Regear devolvido sem ticket não é cancelado pela limpeza (24/11/2026).

Bemdotado #130: pago com o ticket apagado. No site, "Voltar pro baú (ticket
apagado)" põe o pedido de volta em 'aprovado' com sem_ticket=TRUE. A limpeza de
órfãos (pagos_no_site, a cada 20s) cancelava todo aprovado sem ticket aberto —
desfazia o "Voltar pro baú" em 20 segundos. E o Pago no site de pedido sem
ticket agora avisa no canal de logs (antes só um print).

Banco de verdade. Uso: python testes_banco.py test_regear_sem_ticket_real.py
"""
import asyncio
import os
import sys
import types

if not os.environ.get('XNM_BANCO_DESCARTAVEL'):
    print('  (fora da testes_banco.py: pulado)')
    sys.exit(0)

import database
import regear

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


database.init_db()
regear.init_tabelas()
conn = database.get_connection()
c = conn.cursor()
c.execute("SELECT 1 FROM information_schema.columns WHERE table_name='regear_pedidos' AND column_name='sem_ticket'")
checar(c.fetchone() is not None, 'init_tabelas cria a coluna sem_ticket')
c.execute("DELETE FROM regear_pedidos WHERE discord_id LIKE '9991%'")
c.execute("INSERT INTO regear_pedidos (channel_id, discord_id, username, status, sem_ticket) VALUES "
          "('77001', '99911', 'Bemdotado', 'aprovado', TRUE), "
          "('77002', '99912', 'Esquecido', 'aprovado', FALSE) RETURNING id")
ids = [r[0] for r in c.fetchall()]
conn.commit()
database.release(conn)

abertos = database.run_db  # só pra garantir que o módulo carregou
em_aberto = regear.pedidos_em_aberto()
canais = {canal for _, canal, _ in em_aberto}
checar('77001' not in canais, 'pedido sem ticket fica fora da limpeza de órfãos')
checar('77002' in canais, 'aprovado comum com ticket apagado continua na limpeza')
checar(regear.orfaos(em_aberto, lambda c: False) and '77001' not in regear.orfaos(em_aberto, lambda c: False),
       'orfaos() não devolve o canal do pedido sem ticket')

# Ciclo de verdade da limpeza: o sem ticket sobrevive, o outro é cancelado.
cog = regear.RegearCog.__new__(regear.RegearCog) if hasattr(regear, 'RegearCog') else None
cls = cog.__class__ if cog else next(v for v in vars(regear).values()
                                     if isinstance(v, type) and hasattr(v, '_limpar_orfaos'))
cog = cog or cls.__new__(cls)


async def _nao_existe(cid):
    raise regear.discord.NotFound(types.SimpleNamespace(status=404, reason='x'), 'sumiu')

cog.bot = types.SimpleNamespace(get_channel=lambda cid: None, fetch_channel=_nao_existe, guilds=[])
asyncio.run(cog._limpar_orfaos())
conn = database.get_connection()
c = conn.cursor()
c.execute("SELECT channel_id, status FROM regear_pedidos WHERE discord_id LIKE '9991%' ORDER BY channel_id")
st = dict(c.fetchall())
database.release(conn)
checar(st.get('77001') == 'aprovado', f'depois da limpeza o sem ticket continua aprovado ({st})')
checar(st.get('77002') == 'cancelado', 'e o aprovado de ticket apagado comum é cancelado')

# Pago no site sem ticket: aviso no canal de logs e DM, sem tentar o ticket.
logs, dms = [], []


async def log_channel(guild, msg):
    logs.append(msg)


async def atualizar_lista(guild, **kw):
    return None

regear.log_channel = log_channel
regear.atualizar_lista = atualizar_lista
regear.pedir_lista = lambda guild: None     # redesenho à parte (OPS-05): test_regear_lista


async def dm(*a, **kw):
    dms.append(a)

guild = types.SimpleNamespace(get_member=lambda i: types.SimpleNamespace(send=dm))
pedido = {'id': ids[0], 'discord_id': '99911', 'username': 'Bemdotado', 'pago_por': 'Gay'}
asyncio.run(regear.avisar_pago_sem_ticket(guild, pedido, 'Gay (site)'))
checar(logs and 'sem ticket' in logs[0] and 'Bemdotado' in logs[0], f'avisa no canal de logs ({logs})')
checar(len(dms) == 1, 'manda a DM pro player')

conn = database.get_connection()
conn.cursor().execute("DELETE FROM regear_pedidos WHERE discord_id LIKE '9991%'")
conn.commit()
database.release(conn)

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: pedido sem ticket não é cancelado e o Pago avisa nos logs')
