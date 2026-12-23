"""Permissão tirada por comando não volta no próximo boot (SEG-16), em Postgres de verdade.

Revisão de dezembro. As permissões padrão eram gravadas de novo a cada boot, com ON
CONFLICT DO NOTHING: a que a liderança tirava com /configurar_permissao sumia da
tabela e, sem conflito, voltava no restart. Agora cada uma entra uma vez só, e uma
marca no guild_config guarda as que já entraram.

Só roda pela testes_banco.py (Postgres descartável).
Uso:  python testes_banco.py test_permissoes_padrao_real.py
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


import database as D  # noqa: E402
import permissions  # noqa: E402
import regear  # noqa: E402
import welcome  # noqa: E402

MARCA = 'permissoes_padrao'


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


def boot():
    """O que o bot faz ao ligar: as tabelas do regear (cog) e o init_db (on_ready)."""
    with contextlib.redirect_stdout(io.StringIO()):
        regear.init_tabelas()
        D.init_db()
        regear.init_tabelas()        # o on_ready do cog chama de novo


def tem(permissao, cargo):
    return bool(sql('SELECT 1 FROM permissions WHERE permission=%s AND role_name=%s', permissao, cargo))


def zerar():
    sql('DELETE FROM permissions')
    sql('DELETE FROM guild_config WHERE key=%s', MARCA)


def comando(acao, permissao, cargo):
    """Roda o /configurar_permissao de verdade e devolve a resposta."""
    ditas = []

    async def dizer(texto=None, **k):
        ditas.append(texto)

    async def nada(*a, **k):
        pass
    i = types.SimpleNamespace(
        user=types.SimpleNamespace(roles=[types.SimpleNamespace(name='Líder'), types.SimpleNamespace(name='Chefia')]),
        response=types.SimpleNamespace(defer=nada, send_message=dizer), followup=types.SimpleNamespace(send=dizer))
    cog = welcome.WelcomeCog.__new__(welcome.WelcomeCog)
    permissions.invalidar()
    asyncio.run(cog.configurar_permissao.callback(cog, i, acao, permissao, types.SimpleNamespace(name=cargo)))
    return ditas[-1] if ditas else ''


lista_original = getattr(D, 'PERMISSOES_PADRAO', None)
try:
    print('\n-- banco novo')
    zerar()
    boot()
    checar(all(tem(*p) for p in (('financial', 'Líder'), ('events', 'Staff'), ('members', 'Membro'),
                                 ('all', 'Forasteiro'), ('regear', 'Regear'))), 'as permissões padrão entram')
    todas = sorted(map(tuple, sql('SELECT permission, role_name FROM permissions')))

    print('\n-- tirada pela liderança, não volta')
    r = comando('remove', 'events', 'Staff')
    checar('removido' in r and not tem('events', 'Staff'), f'/configurar_permissao tira o cargo ({r!r})')
    comando('remove', 'regear', 'Regear')
    boot()
    checar(not tem('events', 'Staff'), 'Eventos sem Staff continua assim depois do restart')
    checar(not tem('regear', 'Regear'), 'e o Regear também (era gravado por outro caminho)')
    checar(len(sql('SELECT 1 FROM permissions')) == len(todas) - 2, 'as outras continuam')
    comando('add', 'events', 'Staff')
    boot()
    checar(tem('events', 'Staff'), 'posta de volta por comando, fica')

    print('\n-- primeira subida desta versão, com a tabela já em uso')
    sql('DELETE FROM guild_config WHERE key=%s', MARCA)
    sql("DELETE FROM permissions WHERE permission='members' AND role_name='Recrutador'")
    boot()
    checar(not tem('members', 'Recrutador'), 'o que já tinha sido tirado não volta')
    checar(tem('members', 'Membro'), 'o resto fica como estava')

    print('\n-- permissão padrão nova numa versão futura')
    checar(lista_original is not None, 'a lista fica num lugar só (database.PERMISSOES_PADRAO)')
    D.PERMISSOES_PADRAO = tuple(lista_original or ()) + (('events', 'Cargo Novo'), ('novidade', 'Líder'))
    boot()
    checar(tem('events', 'Cargo Novo') and tem('novidade', 'Líder'), 'entra no próximo boot')
    checar(not tem('members', 'Recrutador') and not tem('regear', 'Regear'), 'sem trazer de volta as tiradas')
    D.remove_permission_role('events', 'Cargo Novo')
    boot()
    checar(not tem('events', 'Cargo Novo'), 'e, tirada, também não volta')

    print('\n-- o restart não conserta mais: o último cargo do Financeiro não sai')
    comando('remove', 'financial', 'Vice Líder')
    checar(not tem('financial', 'Vice Líder'), 'com outro cargo no Financeiro, sai normal')
    r = comando('remove', 'financial', 'Líder')
    checar(tem('financial', 'Líder'), 'o último fica: sem ele ninguém usaria mais os comandos da liderança')
    checar(r.startswith('❌') and 'último' in r and '/configurar_permissao' in r, f'e a resposta diz o que fazer ({r!r})')
    comando('add', 'financial', 'Chefia')
    ler, D.get_permission_roles = D.get_permission_roles, lambda p: None      # o sinal de "não consegui ler"
    pode, welcome.is_financial = welcome.is_financial, lambda m: True
    try:
        r = comando('remove', 'financial', 'Líder')
    finally:
        D.get_permission_roles, welcome.is_financial = ler, pode
    checar(tem('financial', 'Líder') and 'Não consegui ler' in r, f'sem conseguir ler as permissões, nada muda ({r!r})')
    r = comando('remove', 'financial', 'Líder')
    checar(not tem('financial', 'Líder') and tem('financial', 'Chefia'), f'com outro no lugar, sai ({r!r})')
finally:
    if lista_original is not None:
        D.PERMISSOES_PADRAO = lista_original
    zerar()
    boot()           # deixa as permissões padrão, como a bateria encontrou
    permissions.invalidar()

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: permissão tirada não volta no restart')
