"""Cobrança de energia: maiúscula diferente é a mesma pessoa (BUG-D3, revisão de dezembro).

Quem pagou a energia de outro virava devedor quando a gestão digitava o nome em
minúsculas: o banco ficava com "Beltrano" +300 e "beltrano" -300, e o bot cobrava
o segundo. Num Postgres de verdade, porque o erro estava no GROUP BY.
Uso: python testes_banco.py test_energia_maiuscula_real.py
"""
import os
import sys

if not os.environ.get('DATABASE_URL'):
    print('  (sem DATABASE_URL: pulado)')
    sys.exit(0)

import database  # noqa: E402
import energy_notifications as en  # noqa: E402
import weekly_report as wr  # noqa: E402

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


conn = database.get_connection()
try:
    c = conn.cursor()
    c.execute('DELETE FROM energy_records')
    c.execute("DELETE FROM site_config WHERE key='energy_guild_members'")
    for minuto, (nome, valor) in enumerate([('Fulano', -300), ('Beltrano', 100), ('Beltrano', 200),
                                            ('beltrano', -300), ('Ciclana', -50), ('ciclana', -10)]):
        c.execute('INSERT INTO energy_records (recorded_at, player, reason, amount) VALUES (%s, %s, %s, %s)',
                  (f'2026-12-20 10:{minuto:02d}:00', nome, 'teste', valor))
    conn.commit()
finally:
    database.release(conn)

cog = en.EnergyNotifications.__new__(en.EnergyNotifications)
devedores = [(d['player'].lower(), d['debt']) for d in cog._get_debtors()]
checar(devedores == [('fulano', 300), ('ciclana', 60)],
       f'cobra o Fulano e a Ciclana (uma vez só, somada), e não quem pagou por ele ({devedores})')
excluidos, en.EXCLUDE = en.EXCLUDE, []
devedores = [(d['player'].lower(), d['debt']) for d in cog._get_debtors()]
checar(devedores == [('fulano', 300), ('ciclana', 60)], f'a mesma conta sem lista de excluídos ({devedores})')
en.EXCLUDE = excluidos
nomes = [d['player'] for d in cog._get_debtors()]
checar('Fulano' in nomes, f'o nome sai como o jogo grava, não em minúsculas ({nomes})')

rel = wr.WeeklyReportCog.__new__(wr.WeeklyReportCog)
top = [(d['name'].lower(), abs(d['debt'])) for d in (rel._get_stats().get('top_debtors') or [])]
checar(top == [('fulano', 300), ('ciclana', 60)], f'o relatório semanal conta igual ({top})')

print(f'\n{len(falhas)} FALHA(S)' if falhas else '\ntudo ok')
sys.exit(1 if falhas else 0)
