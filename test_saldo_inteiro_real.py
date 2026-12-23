"""Os saldos com fração viram prata inteira uma vez só (BUG-D8 e DAD-03), em Postgres de verdade.

Revisão de dezembro. Cinco saldos ficaram com centavos (ex.: 333.333,1111), de
divisões de julho a outubro, antes de o depósito cortar a fração. Nada cria fração
nova, mas zerar ou confiscar uma dessas contas copiava os centavos para o extrato.
A liderança aprovou arredondar uma vez, com lançamento de acerto no extrato. É
prata, então o que se prova aqui é:
- só muda quem tem fração, e o extrato continua batendo com o saldo;
- roda uma vez só, mesmo com duas subidas ao mesmo tempo;
- se falhar no meio, nada muda, e a próxima subida tenta de novo.

Só roda pela testes_banco.py (Postgres descartável).
Uso:  python testes_banco.py test_saldo_inteiro_real.py
"""
import contextlib
import io
import os
import sys
import threading
import time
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

MARCA = 'acerto_fracao_2026_12'
# (conta, saldo antes, saldo depois)
FRACAO = (('941', 333333.1111, 333333), ('942', 1250000.8889, 1250001), ('943', 0.3333, 0),
          ('944', 98765432.5556, 98765433), ('945', 2480000.2222, 2480000))
INTEIROS = (('946', 1500000), ('947', 0))
CONTAS = [f[0] for f in FRACAO] + [i[0] for i in INTEIROS] + ['948', '949']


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
    for t in ('transactions', 'players', 'member_departures'):
        sql(f'DELETE FROM {t} WHERE discord_id = ANY(%s)', CONTAS)
    sql('DELETE FROM guild_config WHERE key=%s', MARCA)


def conta(did, saldo, no_extrato=None):
    """Conta com o extrato somando o saldo (ou `no_extrato`, se a conta já divergia)."""
    sql('INSERT INTO players(discord_id,username,balance,total_earned) VALUES(%s,%s,%s,%s)',
        did, 'Fulano', saldo, saldo)
    sql("INSERT INTO transactions(discord_id,amount,type,description) VALUES(%s,%s,'loot','Evento: teste')",
        did, saldo if no_extrato is None else no_extrato)


def cenario():
    limpar()
    for did, antes, _ in FRACAO:
        conta(did, antes)
    for did, valor in INTEIROS:
        conta(did, valor)


def saldo(did):
    return float(sql('SELECT balance FROM players WHERE discord_id=%s', did)[0][0])


def saldos():
    return {did: float(b) for did, b in
            sql('SELECT discord_id, balance FROM players WHERE discord_id = ANY(%s)', CONTAS)}


def extrato(did):
    return float(sql('SELECT COALESCE(SUM(amount),0) FROM transactions WHERE discord_id=%s', did)[0][0])


def lancamentos():
    """{conta: [valores]} do que entrou no extrato além do saldo de partida."""
    r = {}
    for did, valor in sql("SELECT discord_id, amount FROM transactions WHERE discord_id = ANY(%s) "
                          "AND type <> 'loot' ORDER BY id", CONTAS):
        r.setdefault(did, []).append(float(valor))
    return r


def marca():
    linhas = sql('SELECT value FROM guild_config WHERE key=%s', MARCA)
    return linhas[0][0] if linhas else None


def subir():
    """Uma subida do bot. Devolve (log normal, log de erro)."""
    normal, erro = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(normal), contextlib.redirect_stderr(erro):
        D.init_db()
    return normal.getvalue(), erro.getvalue()


ESPERADO = {did: depois for did, _, depois in FRACAO} | dict(INTEIROS)
arredondar = getattr(D, 'arredondar_saldos_com_fracao', None)

try:
    print('\n-- a subida do bot arredonda os saldos com fração')
    cenario()
    log, erro = subir()
    checar(saldos() == ESPERADO, f'os 5 ficam inteiros e os outros não mudam ({saldos()})')
    checar(not erro, f'sem erro no log ({erro.strip()[:120]!r})')
    feitos = lancamentos()
    checar(sorted(feitos) == [f[0] for f in FRACAO] and all(len(v) == 1 for v in feitos.values()),
           f'um lançamento de acerto para cada um dos 5, e nenhum para saldo inteiro ({feitos})')
    checar(all(abs(saldo(d) - extrato(d)) < 1e-6 for d in ESPERADO), 'o extrato soma igual ao saldo em todas as contas')
    checar(all(abs(v[0]) <= 0.5 for v in feitos.values()), 'nenhum acerto passa de meia prata')
    linhas = sql("SELECT DISTINCT type, description, created_by FROM transactions WHERE discord_id = ANY(%s) "
                 "AND type <> 'loot'", CONTAS)
    checar(len(linhas) == 1 and linhas[0][0] == 'adjustment' and 'arredondado' in linhas[0][1] and linhas[0][2],
           f'o extrato diz que é acerto de arredondamento ({linhas})')
    checar(all(float(t) == a for (t,), (_, a, _) in zip(
        sql('SELECT total_earned FROM players WHERE discord_id = ANY(%s) ORDER BY discord_id', [f[0] for f in FRACAO]),
        FRACAO)), 'o total ganho não muda (acerto não é ganho)')
    checar(bool(marca()), f'a marca fica no guild_config ({marca()!r})')
    checar('5 saldo' in log, f'o log diz quantos foram ({log.strip()!r})')

    print('\n-- uma vez só')
    antes = (saldos(), lancamentos(), marca())
    log, erro = subir()
    checar((saldos(), lancamentos(), marca()) == antes and not erro, 'a 2ª subida não muda nada')
    checar('saldo' not in log, f'e o log fica quieto ({log.strip()!r})')

    print('\n-- conta que já não batia continua com a mesma diferença')
    cenario()
    conta('948', 1000.25, no_extrato=900)
    subir()
    checar(saldo('948') == 1000 and abs((saldo('948') - extrato('948')) - 100.25) < 1e-6,
           f'saldo 1000,25 com extrato 900: a diferença continua 100,25 ({saldo("948") - extrato("948")})')

    print('\n-- saída esperando a staff: o valor do aviso é cópia do saldo')
    cenario()
    dep = D.create_member_departure('942', 'Fulano', 1250000.8889)
    subir()
    tirado = D.confiscar_saida(dep, 'Staff')
    checar(tirado == 1250001 and saldo('942') == 0, f'o confisco leva o saldo inteiro ({tirado}, sobra {saldo("942")})')
    checar(lancamentos().get('942', [0])[-1] == -1250001, f'e o lançamento é inteiro ({lancamentos().get("942")})')

    print('\n-- falha no meio desfaz tudo')
    cenario()
    antes = saldos()
    original, vezes = D._inserir_extrato, []

    def falha_no_terceiro(*a):
        vezes.append(1)
        if len(vezes) == 3:
            raise RuntimeError('banco caiu no meio')
        return original(*a)

    D._inserir_extrato = falha_no_terceiro
    try:
        log, erro = subir()
    finally:
        D._inserir_extrato = original
    checar(len(vezes) == 3, f'a falha aconteceu no 3º lançamento ({len(vezes)})')
    checar(saldos() == antes and not lancamentos() and marca() is None,
           'nenhum saldo mudou, nenhum lançamento entrou e não ficou marca')
    checar('banco caiu no meio' in erro, f'o erro vai para o log ({erro.strip()[:140]!r})')
    checar('PostgreSQL inicializado' in log, 'e o resto da subida segue')
    subir()
    checar(saldos() == ESPERADO and sorted(lancamentos()) == [f[0] for f in FRACAO], 'a próxima subida faz o acerto')

    checar(callable(arredondar), 'existe database.arredondar_saldos_com_fracao')
    if callable(arredondar):
        print('\n-- duas subidas ao mesmo tempo')
        cenario()
        antes = saldos()
        trava = D.get_connection()
        ct = trava.cursor()
        ct.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (MARCA,))
        with contextlib.redirect_stdout(io.StringIO()):
            fios = [threading.Thread(target=arredondar) for _ in range(2)]
            for f in fios:
                f.start()
            time.sleep(1)
            esperando = all(f.is_alive() for f in fios) and saldos() == antes
            trava.commit()
            D.release(trava)
            for f in fios:
                f.join(20)
        checar(esperando, 'as duas esperam a trava, sem mexer em nada')
        checar(saldos() == ESPERADO and all(len(v) == 1 for v in lancamentos().values()) and len(lancamentos()) == 5,
               f'só uma faz o acerto: 1 lançamento por conta ({lancamentos()})')

        print('\n-- pagamento no mesmo instante')
        cenario()
        pagando = D.get_connection()
        cp = pagando.cursor()
        cp.execute("UPDATE players SET balance=balance-100 WHERE discord_id='941'")
        cp.execute("INSERT INTO transactions(discord_id,amount,type) VALUES('941',-100,'loot')")
        with contextlib.redirect_stdout(io.StringIO()):
            fio = threading.Thread(target=arredondar)
            fio.start()
            fio.join(1)
            esperou = fio.is_alive()
            pagando.commit()
            D.release(pagando)
            fio.join(20)
        checar(esperou, 'o acerto espera o pagamento terminar')
        checar(saldo('941') == 333233 and abs(saldo('941') - extrato('941')) < 1e-6,
               f'e arredonda o saldo de depois do pagamento ({saldo("941")}, extrato {extrato("941")})')

    print('\n-- nada com fração')
    limpar()
    conta('946', 1500000)
    log, erro = subir()
    checar(saldos() == {'946': 1500000} and not lancamentos() and not erro, 'nada muda')
    checar(bool(marca()), f'e a marca fica, para não olhar de novo ({marca()!r})')
finally:
    limpar()
    D.init_db()      # deixa a marca, como a bateria encontrou o banco

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: saldo com fração vira inteiro uma vez, com lançamento no extrato')
