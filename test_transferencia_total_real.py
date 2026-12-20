"""Transferência entre membros não conta como ganho de quem recebe (BUG-D6), em Postgres de verdade.

Revisão de dezembro. O /transferir_saldo somava o valor no total ganho
(total_earned) de quem recebia. Quem mandou já tinha ganho aquela prata, então a
mesma prata contava duas vezes no ranking. Bônus e loot continuam somando.

Só roda pela testes_banco.py (Postgres descartável).
Uso:  python testes_banco.py test_transferencia_total_real.py
"""
import os
import sys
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


def jogador(did, saldo, ganho):
    sql('DELETE FROM players WHERE discord_id=%s', did)
    sql('DELETE FROM transactions WHERE discord_id=%s', did)
    sql('INSERT INTO players(discord_id,username,balance,total_earned) VALUES(%s,%s,%s,%s)', did, 'Teste', saldo, ganho)


def conta(did):
    saldo, ganho = sql('SELECT balance, total_earned FROM players WHERE discord_id=%s', did)[0]
    return float(saldo), float(ganho)


print('\n-- transferência')
jogador('901', 1000, 1000)
jogador('902', 0, 50)
ok, novo = D.transfer_balance('901', 'Remetente', '902', 'Destino', 300)
checar(ok and novo == 700, f'transferiu e o remetente ficou com 700 ({ok}, {novo})')
checar(conta('902') == (300, 50), f'quem recebe: saldo 300, total ganho continua 50 ({conta("902")})')
checar(conta('901') == (700, 1000), f'quem manda: total ganho continua 1.000 ({conta("901")})')
tipos = sorted(r[0] for r in sql("SELECT type FROM transactions WHERE discord_id IN ('901','902')"))
checar(tipos == ['transfer_in', 'transfer_out'], f'extrato das duas pontas ({tipos})')

print('\n-- bônus continua somando')
D.update_player_balance('902', 'Destino', 200, ('bonus', 'Bônus', 'staff'))
checar(conta('902') == (500, 250), f'bônus de 200: total ganho 50 -> 250 ({conta("902")})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: transferência não conta como ganho de quem recebe')
