"""Trava de saldo em Postgres de verdade (TES-02): débito e transferência nunca deixam saldo negativo.

Revisão de dezembro. O debit_player_balance e o transfer_balance têm a trava
certa ("AND balance >= valor" no mesmo UPDATE), mas nenhum teste quebrava se
alguém tirasse essa trava: os testes que chamam as duas usam banco de mentira e
só conferem o extrato. Aqui o banco é de verdade.

Só roda pela testes_banco.py (Postgres descartável).
Uso:  python testes_banco.py test_trava_saldo_real.py
"""
import os
import sys
import threading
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


import database as D  # noqa: E402

EXTRATO = ('teste', 'Teste da trava de saldo', 'teste')
CONTAS = ('921', '922', '923', '924')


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


def jogador(did, saldo):
    sql('DELETE FROM transactions WHERE discord_id=%s', did)
    sql('DELETE FROM players WHERE discord_id=%s', did)
    sql('INSERT INTO players(discord_id,username,balance,total_earned) VALUES(%s,%s,%s,%s)', did, 'Teste', saldo, saldo)


def saldo(did):
    return float(sql('SELECT balance FROM players WHERE discord_id=%s', did)[0][0])


def extrato(did):
    return sql('SELECT COUNT(*) FROM transactions WHERE discord_id=%s', did)[0][0]


print('\n-- débito maior que o saldo')
jogador('921', 100)
r = D.debit_player_balance('921', 'Teste', 150, EXTRATO)
checar(r is None, f'debitar 150 de quem tem 100 é recusado ({r})')
checar(saldo('921') == 100, f'o saldo continua 100 ({saldo("921")})')
checar(extrato('921') == 0, f'nenhuma linha no extrato ({extrato("921")})')
r = D.debit_player_balance('921', 'Teste', 100, EXTRATO)
checar(r is not None and float(r) == 0, f'debitar o saldo inteiro passa e zera ({r})')

print('\n-- transferência maior que o saldo')
jogador('922', 100)
jogador('923', 0)
ok, novo = D.transfer_balance('922', 'Remetente', '923', 'Destino', 150)
checar(not ok, f'transferir 150 de quem tem 100 é recusado ({ok}, {novo})')
checar((saldo('922'), saldo('923')) == (100, 0), f'os dois saldos ficam como estavam ({saldo("922")}, {saldo("923")})')
checar(extrato('922') + extrato('923') == 0, 'nenhuma linha no extrato')

print('\n-- dois débitos de 80 ao mesmo tempo, com saldo 100')
RODADAS = 10
erradas = []
for rodada in range(RODADAS):
    jogador('924', 100)
    largada = threading.Barrier(2)
    resultados = []

    def debita():
        largada.wait()
        resultados.append(D.debit_player_balance('924', 'Teste', 80, EXTRATO))

    fios = [threading.Thread(target=debita) for _ in range(2)]
    for f in fios:
        f.start()
    for f in fios:
        f.join(30)
    passaram = sum(r is not None for r in resultados)
    if (passaram, saldo('924'), extrato('924')) != (1, 20, 1):
        erradas.append((rodada, passaram, saldo('924'), extrato('924')))
checar(not erradas, f'nas {RODADAS} rodadas só um passa, o saldo fica 20 e o extrato tem 1 linha ({erradas[:3] or "todas certas"})')

for did in CONTAS:
    sql('DELETE FROM transactions WHERE discord_id=%s', did)
    sql('DELETE FROM players WHERE discord_id=%s', did)

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: a trava de saldo segura débito e transferência')
