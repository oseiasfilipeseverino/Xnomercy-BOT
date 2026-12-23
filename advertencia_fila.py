"""Pede advertências pro KOBRA de fora do Discord (o Claude usa isto).

Grava o pedido na tabela advertencia_fila; o bot (advertencias.py) pega em até
30s, manda as DMs e grava o resumo de volta.

Roda dentro do container do bot no Railway, que já tem a conexão com o banco:
  python advertencia_fila.py pedir --nicks "a, b" --motivo "..."
  python advertencia_fila.py ver        (últimos pedidos)
  python advertencia_fila.py contagem   (faltas por nick)

Nunca imprime a URL do banco.
"""
import argparse
import os
import sys
from urllib.parse import urlparse

import pg8000.dbapi

sys.stdout.reconfigure(encoding='utf-8')


def conectar():
    # Só a DATABASE_URL, que aponta pro endereço interno do Railway. A pública era
    # usada antes dela: se um dia abrissem a porta do banco, o pedido passaria pela
    # internet sem ninguém ter escolhido (SEG-18, revisão de 12/2026).
    bruta = os.environ.get('DATABASE_URL')
    if not bruta:
        sys.exit('Sem DATABASE_URL: rode dentro do container do bot no Railway.')
    u = urlparse(bruta)
    return pg8000.dbapi.connect(host=u.hostname, port=u.port or 5432, database=u.path[1:],
                                user=u.username, password=u.password, ssl_context=True, timeout=15)


def criar_fila(c):
    c.execute('''CREATE TABLE IF NOT EXISTS advertencia_fila (
        id SERIAL PRIMARY KEY, nicks TEXT NOT NULL, motivo TEXT DEFAULT '',
        autor TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'pendente',
        resumo TEXT DEFAULT '', created_at TIMESTAMP NOT NULL DEFAULT NOW(),
        done_at TIMESTAMP)''')


def pedir(c, nicks, motivo, autor):
    c.execute('INSERT INTO advertencia_fila (nicks, motivo, autor) VALUES (%s,%s,%s) RETURNING id',
              (nicks, motivo, autor))
    print(f'Pedido {c.fetchone()[0]} na fila. O KOBRA envia em até 30s.')


def ver(c, quantos):
    # O banco guarda em UTC; aqui sai no horário de Brasília, como no bot.
    c.execute('''SELECT id, status, created_at AT TIME ZONE 'UTC' AT TIME ZONE 'America/Sao_Paulo',
                        motivo, resumo FROM advertencia_fila
                 ORDER BY id DESC LIMIT %s''', (quantos,))
    for pid, status, quando, motivo, resumo in c.fetchall():
        print(f'#{pid} [{status}] {quando:%d/%m %H:%M} — {motivo}')
        if resumo:
            print(resumo)
        print()


def contagem(c):
    c.execute('''SELECT to_regclass('advertencias')''')
    if c.fetchone()[0] is None:
        print('Nenhuma advertência registrada ainda.')
        return
    # Mesma janela do bot: só os últimos 30 dias contam.
    c.execute('''SELECT MIN(player), COUNT(*) FROM advertencias
                 WHERE created_at > NOW() - INTERVAL '30 days'
                 GROUP BY LOWER(player) ORDER BY COUNT(*) DESC, MIN(player)''')
    for p, n in c.fetchall():
        print(f'{p}: {n}/3')


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='acao', required=True)
    p = sub.add_parser('pedir')
    p.add_argument('--nicks', required=True)
    p.add_argument('--motivo', required=True)
    p.add_argument('--autor', default='Liderança (via Claude)')
    v = sub.add_parser('ver')
    v.add_argument('--quantos', type=int, default=3)
    sub.add_parser('contagem')
    a = ap.parse_args()

    conn = conectar()
    try:
        c = conn.cursor()
        criar_fila(c)
        if a.acao == 'pedir':
            pedir(c, a.nicks, a.motivo, a.autor)
        elif a.acao == 'ver':
            ver(c, a.quantos)
        else:
            contagem(c)
        conn.commit()
    finally:
        conn.close()


if __name__ == '__main__':
    main()
