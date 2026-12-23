"""/transferir_saldo com a pergunta antes, em Postgres de verdade (22/12/2026).

Quem decide é o banco, no clique: o saldo pode ter mudado desde a pergunta, e dois pedidos
abertos ao mesmo tempo podem disputar a mesma prata. Aqui o comando, os botões, o run_db e o
transfer_balance são os de verdade; só o Discord é de mentira. Textos, visibilidade e falhas do
Discord estão no test_transferir_privado.py.

Só roda pela testes_banco.py (Postgres descartável).
Uso:  python testes_banco.py test_transferir_real.py
"""
import asyncio
import contextlib
import io
import os
import sys
import types
from urllib.parse import urlparse

if not os.environ.get('XNM_BANCO_DESCARTAVEL'):
    print('  (fora da testes_banco.py: pulado)')
    sys.exit(0)
assert urlparse(os.environ['DATABASE_URL']).hostname in ('127.0.0.1', 'localhost', '::1', 'postgres'), 'banco não é local'

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import bank  # noqa: E402
import database as D  # noqa: E402

DE, PARA = '931', '932'
bank.is_member = lambda u: True


def sql(q, *a):
    c = D.get_connection()
    try:
        k = c.cursor()
        k.execute(q, a)
        linhas = k.fetchall() if k.description else []
        c.commit()
        return linhas
    finally:
        D.release(c)


def limpar():
    for did in (DE, PARA):
        sql('DELETE FROM transactions WHERE discord_id=%s', did)
        sql('DELETE FROM players WHERE discord_id=%s', did)


def recomecar(saldo):
    limpar()
    for did, nome, valor in ((DE, 'Ana', saldo), (PARA, 'Bia', 0)):
        sql('INSERT INTO players(discord_id,username,balance,total_earned) VALUES(%s,%s,%s,%s)', did, nome, valor, valor)


def contas():
    """(saldo de quem manda, saldo de quem recebe, lançamentos de transferência no extrato)"""
    s = [int(sql('SELECT balance FROM players WHERE discord_id=%s', d)[0][0]) for d in (DE, PARA)]
    t = sorted((d, tipo, int(v)) for d, tipo, v in
               sql("SELECT discord_id, type, amount FROM transactions WHERE type LIKE 'transfer%%'"
                   ' AND discord_id IN (%s,%s)', DE, PARA))
    return (*s, t)


async def nada(*a, **k):
    pass


def membro(i, nome):
    return types.SimpleNamespace(id=int(i), bot=False, display_name=nome, mention=f'<@{i}>', send=nada,
                                 display_avatar=types.SimpleNamespace(url='http://x'))


class Interacao:
    """Serve de comando e de clique: guarda só a tela de quem usou e a view que veio na pergunta."""

    def __init__(self):
        self.user, self.guild, self.data = membro(DE, 'Ana'), None, {}
        self.response = self.followup = self
        self.tela, self.view = '', None

    def is_done(self):
        return True

    async def defer(self, **k):
        pass

    async def send(self, content=None, *, view=None, ephemeral=False, **k):
        if ephemeral:
            self.tela, self.view = content, view or self.view

    async def edit_original_response(self, *, content=None, **k):
        await asyncio.sleep(0)      # a ida ao Discord dá a vez ao outro clique
        self.tela = content

    edit_message, send_message = edit_original_response, send


async def pedir(valor):
    cmd = Interacao()
    await bank.BankCog.transferir_saldo.callback(bank.BankCog(None), cmd, membro(PARA, 'Bia'), str(valor), '')
    return cmd


async def clicar(*pedidos, botao='Transferir'):
    """Um clique em cada pedido, todos ao mesmo tempo, pelo caminho do discord.py."""
    await asyncio.gather(*[p.view._scheduled_task(next(b for b in p.view.children if botao in b.label), Interacao())
                           for p in pedidos if p.view])


print('\n-- a pergunta não mexe no banco')
recomecar(1000)


async def so_perguntar():
    return await pedir(300)

p = asyncio.run(so_perguntar())
checar(contas() == (1000, 0, []), f'antes do clique os saldos e o extrato ficam como estavam ({contas()})')
checar('700 prata' in p.tela and p.view is not None, f'a pergunta diz quanto sobra ({p.tela!r})')

print('\n-- dois cliques ao mesmo tempo')
erradas = []
for rodada in range(10):
    recomecar(1000)

    async def dois_cliques():
        p = await pedir(300)
        await clicar(p, p)

    asyncio.run(dois_cliques())
    if contas() != (700, 300, [(DE, 'transfer_out', -300), (PARA, 'transfer_in', 300)]):
        erradas.append(contas())
checar(not erradas, f'nas 10 rodadas: uma transferência, um par de lançamentos no extrato ({erradas[:2] or "todas certas"})')

print('\n-- o saldo caiu entre a pergunta e o clique')
recomecar(1000)


async def saldo_caiu():
    p = await pedir(300)
    antes = contas()
    await D.run_db(D.debit_player_balance, DE, 'Ana', 900, ('teste', 'Saque no meio', 'teste'))
    await clicar(p)
    return antes, p

antes, p = asyncio.run(saldo_caiu())
checar(antes == (1000, 0, []) and contas() == (100, 0, []), f'o banco recusa e nada muda ({antes}, {contas()})')
checar('Saldo insuficiente' in p.tela and '**100 prata**' in p.tela, f'e a mensagem mostra o saldo de agora ({p.tela!r})')

print('\n-- o banco recusa por falta de saldo e cai logo em seguida')
recomecar(1000)


def cair():
    raise OSError('banco fora')


async def recusa_e_cai():
    p = await pedir(300)
    await D.run_db(D.debit_player_balance, DE, 'Ana', 900, ('teste', 'Saque no meio', 'teste'))
    transferir, conectar = D.transfer_balance, D.get_connection

    def recusar_e_cair(*a):
        resposta = transferir(*a)
        D.get_connection = cair
        return resposta

    D.transfer_balance = recusar_e_cair
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            await clicar(p)
    finally:
        D.transfer_balance, D.get_connection = transferir, conectar
    return p

p = asyncio.run(recusa_e_cai())
# O "indisponível" prova que a queda foi na leitura do saldo, e não antes nem depois.
checar('Saldo insuficiente' in p.tela and '**indisponível**' in p.tela,
       f'a mensagem termina com a recusa, em vez de ficar presa em "Transferindo…" ({p.tela!r})')
checar(contas() == (100, 0, []), f'e nada foi transferido ({contas()})')

print('\n-- cancelar e deixar passar o prazo')
recomecar(1000)


async def desistir():
    p = await pedir(300)
    await clicar(p, botao='Cancelar')
    await clicar(p)
    q = await pedir(300)
    if q.view:
        await q.view.on_timeout()
    await clicar(q)

asyncio.run(desistir())
checar(contas() == (1000, 0, []), f'nada muda, nem clicando em transferir depois ({contas()})')

print('\n-- dois pedidos abertos, com saldo para um só')
erradas = []
for rodada in range(10):
    recomecar(1000)

    async def dois_pedidos():
        a, b = await pedir(800), await pedir(800)
        await clicar(a, b)
        return sorted(('Transferiu' in x.tela, 'Saldo insuficiente' in x.tela) for x in (a, b))

    telas = asyncio.run(dois_pedidos())
    esperado = (200, 800, [(DE, 'transfer_out', -800), (PARA, 'transfer_in', 800)])
    if contas() != esperado or telas != [(False, True), (True, False)]:
        erradas.append((contas(), telas))
checar(not erradas, f'nas 10 rodadas: um passa e o outro ouve "Saldo insuficiente" ({erradas[:2] or "todas certas"})')

limpar()

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: com banco de verdade, a prata só sai no clique, uma vez só')
