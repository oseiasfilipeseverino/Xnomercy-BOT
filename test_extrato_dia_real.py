"""/extrato_dia soma o que caiu na conta de verdade (BUG-D9), em Postgres de verdade.

Revisão de dezembro. O fechamento do dia era aproximado:
- o "Pago aos players" era valor por pessoa x pessoas, e o valor por pessoa do site
  é uma média arredondada, só para mostrar;
- o evento ficava no dia do ENVIO. Enviado de noite e aprovado de manhã, ele saía
  num dia e o pagamento no outro;
- os eventos do próprio bot (/depositar_evento) nem apareciam.
Agora vale o dia da aprovação e a soma dos lançamentos de loot.

Usa um dia de duas semanas atrás, para não misturar com o que os outros testes gravam.
Só roda pela testes_banco.py (Postgres descartável).
Uso:  python testes_banco.py test_extrato_dia_real.py
"""
import asyncio
import json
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
import permissions  # noqa: E402

DIA = 14                 # dias atrás; a véspera é o 15
GENTE = ('951', '952', '953')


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


def momento(dias, hora):
    """Hora de Brasília, tantos dias atrás, como expressão do Postgres (timestamptz)."""
    return (f"(((NOW() AT TIME ZONE 'America/Sao_Paulo')::date - {dias} + TIME '{hora}') "
            "AT TIME ZONE 'America/Sao_Paulo')")


def limpar():
    sql("DELETE FROM pending_splits WHERE submitted_by='Teste extrato'")
    sql("DELETE FROM scheduled_events WHERE created_by='Teste extrato'")
    sql("DELETE FROM event_participants WHERE discord_id = ANY(%s)", list(GENTE))
    sql("DELETE FROM events WHERE creator_name='Teste extrato'")
    for t in ('transactions', 'players'):
        sql(f'DELETE FROM {t} WHERE discord_id = ANY(%s)', list(GENTE))


def split(titulo, loot, reparo, valores, enviado):
    """Split do site esperando aprovação, enviado em `enviado`."""
    ev = sql("INSERT INTO scheduled_events (title, channel_id, slots, scheduled_time, status, created_by) "
             "VALUES (%s, '1', '[]', '21:00', 'pending_split', 'Teste extrato') RETURNING id", titulo)[0][0]
    gente = [{'name': f'P{d}', 'discord_id': d, 'pct': 100, 'amount': v} for d, v in zip(GENTE, valores)]
    sid = sql('INSERT INTO pending_splits (event_id, total_loot, repair_cost, guild_tax_pct, vendor_tax_pct, '
              'per_player, num_players, participants_json, submitted_by, submitted_at) '
              f"VALUES (%s,%s,%s,10,5,%s,%s,%s,'Teste extrato',{enviado} AT TIME ZONE 'UTC') RETURNING id",
              ev, loot, reparo, sum(valores) // len(valores), len(valores), json.dumps(gente))[0][0]
    return sid, ev, gente


def aprovar(sid, ev, gente, titulo, quando):
    """A aprovação de verdade (as duas funções do botão), depois levada para `quando`."""
    antes = sql('SELECT COALESCE(MAX(id),0) FROM transactions')[0][0]
    assert D.approve_pending_split(sid, 'Staff')
    D.save_split_participants(ev, gente, titulo)
    sql(f"UPDATE pending_splits SET reviewed_at={quando} AT TIME ZONE 'UTC' WHERE id=%s", sid)
    sql(f'UPDATE transactions SET created_at=({quando})::text WHERE id>%s', antes)


class Follow:
    def __init__(self):
        self.embeds = []

    async def send(self, *a, embed=None, **k):
        self.embeds.append(embed)


def extrato_dia(dias):
    """Roda o comando de verdade e devolve o texto do embed."""
    async def nada(*a, **k):
        pass
    i = types.SimpleNamespace(response=types.SimpleNamespace(defer=nada, send_message=nada), followup=Follow(),
                              user=types.SimpleNamespace(id=1, display_name='Staff', roles=[]))
    cog = bank.BankCog.__new__(bank.BankCog)
    asyncio.run(cog.extrato_dia.callback(cog, i, dias, False))
    e = i.followup.embeds[-1]
    return '\n'.join([e.description or ''] + [f'{f.name}\n{f.value}' for f in e.fields] + [e.footer.text or ''])


permissions.has_permission = lambda m, p: True
limpar()
try:
    print('\n-- evento enviado às 23:30 e aprovado às 10:00 do dia seguinte')
    sid, ev, gente = split('Roads da madrugada', 1_300_000, 100_000, (400_000, 400_000, 200_001), momento(DIA + 1, '23:30'))
    checar('Roads da madrugada ⚠️' in extrato_dia(DIA + 1), 'enquanto espera, aparece no dia do envio, marcado')
    aprovar(sid, ev, gente, 'Roads da madrugada', momento(DIA, '10:00'))
    vespera, dia = extrato_dia(DIA + 1), extrato_dia(DIA)
    checar('Roads da madrugada' not in vespera, f'aprovado, sai do dia do envio ({vespera[:60]!r})')
    checar('**10:00** · Roads da madrugada' in dia, f'e entra no dia da aprovação, com a hora dela ({dia[:120]!r})')
    checar('Pago aos players: 1,000,001 prata' in dia,
           f'o pago é a soma dos lançamentos (1.000.001), e não 3 x 333.333 ({dia[dia.find("Pago"):][:50]!r})')
    checar('Ficou pra guild: 199,999 prata' in dia, f'loot - reparo - pago ({dia[dia.find("Ficou"):][:50]!r})')

    print('\n-- recusado e outros lançamentos do dia ficam fora do fechamento')
    sid2, _, _ = split('Evento recusado', 9_000_000, 0, (3_000_000,) * 3, momento(DIA + 1, '22:00'))
    D.reject_pending_split(sid2, 'Staff')
    sql(f"UPDATE pending_splits SET reviewed_at={momento(DIA, '11:00')} AT TIME ZONE 'UTC' WHERE id=%s", sid2)
    for tipo, valor in (('bonus', 5_000_000), ('payment', -700_000), ('adjustment', 0.4)):
        sql(f"INSERT INTO transactions (discord_id, amount, type, created_at) VALUES ('951', %s, %s, ({momento(DIA, '12:00')})::text)",
            valor, tipo)
    dia = extrato_dia(DIA)
    checar('Evento recusado ⚠️' in dia, 'o recusado aparece marcado')
    checar('Loot bruto: **1,300,000 prata**' in dia and 'Pago aos players: 1,000,001 prata' in dia,
           f'e não entra na conta, nem bônus nem pagamento ({dia[dia.find("Loot bruto"):][:90]!r})')

    print('\n-- evento do próprio bot (/depositar_evento)')
    eid = D.create_event('g', '951', 'Teste extrato', 'Gank do bot')
    for d in GENTE[:2]:
        D.add_event_participant(eid, d, f'P{d}')
    assert D.deposit_event(eid, 1_000_000, 0, 850_000) and D.approve_event(eid, 'Staff', 1)
    antes = sql('SELECT MAX(id) FROM transactions')[0][0]
    D.credit_event_participants(eid, 'Gank do bot', [('951', 'P951', 425_000), ('952', 'P952', 425_000)], 'Staff')
    sql(f"UPDATE events SET approved_at=to_char({momento(DIA, '15:00')} AT TIME ZONE 'UTC', "
        "'YYYY-MM-DD\"T\"HH24:MI:SS.US') WHERE id=%s", eid)      # o formato que o approve_event grava
    sql(f'UPDATE transactions SET created_at=({momento(DIA, "15:00")})::text WHERE id>%s', antes)
    dia = extrato_dia(DIA)
    checar('**15:00** · Gank do bot' in dia, f'aparece na lista ({dia[:300]!r})')
    checar('Loot bruto: **2,300,000 prata**' in dia and 'Pago aos players: 1,850,001 prata' in dia
           and 'Ficou pra guild: 349,999 prata' in dia,
           f'e entra dos dois lados da conta ({dia[dia.find("Loot bruto"):][:150]!r})')
    checar('aprova' in dia.splitlines()[-1], f'o rodapé diz que é pelo dia da aprovação ({dia.splitlines()[-1]!r})')
finally:
    limpar()

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: /extrato_dia fecha com o que caiu na conta')
