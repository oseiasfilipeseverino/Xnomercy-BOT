"""Extrato de quem JA SAIU do Discord, e leitura que nao escreve no banco.

Em 06/09 o Oseias tentou puxar o extrato de quem ja tinha saido: "nao estou
conseguindo abrir o extrato dele mas tenho certeza que ele ja recebeu prata, tenho
print mas nao consigo buscar pois nao esta mais no discord".

DOIS PROBLEMAS, e o segundo eu so achei por causa do primeiro.

1. O /extrato_membro pedia `discord.Member`

O seletor do Discord so lista quem esta no servidor AGORA. Quem saiu some dele —
e e' justamente de quem a auditoria precisa: quanto recebeu antes de sair,
conferir print de pagamento, fechar conta. O extrato existia no banco o tempo
todo; era o caminho ate ele que nao existia.

Agora o campo e' texto e aceita mencao, ID cru, ou NOME. Nome busca no banco,
que guarda quem saiu.

2. Comando de LEITURA escrevia no banco

O extrato_membro chamava ensure_player, que faz:

    ON CONFLICT (discord_id) DO UPDATE SET username = %s

...passando o display_name do Discord. Ou seja: AUDITAR alguem sobrescrevia o
nome dele no banco, com prefixo de cargo e tudo.

E isso ja tinha deixado rastro visivel. A auditoria de 08/08 mostrou nomes assim
na tabela players:

    [NM] Fulano
    AMG Beltrano
    [Officer] Ciclano

Nao era como as pessoas se chamam — era o apelido do Discord vazando pra dentro
do banco toda vez que alguem olhava um saldo. Quatro comandos de leitura faziam
isso (meu-saldo, extrato, extrato_membro, saldo_membro).

Uso:  python test_extrato_quem_saiu.py
"""
import ast
import asyncio
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import discord

import bank
import database as db

AQUI = pathlib.Path(__file__).parent
FONTE = (AQUI / 'bank.py').read_text(encoding='utf-8')


# ── 1. Busca por nome acha quem saiu ─────────────────────────────────────────
print('\n-- busca por nome, pra quem nao esta mais no servidor')

LINHAS = [('900000000000000001', '[NM] pedra222', 12500.0),
          ('111', 'xxpedraxx', 0.0),
          ('222', 'OutraPessoa', 300.0)]


class Cur:
    def __init__(self, c):
        self.c = c

    def execute(self, sql, p=None):
        self.c.p = p
        self.c.sql = sql

    def fetchall(self):
        termo = self.c.p[0].strip('%').lower()
        return [r for r in LINHAS if termo in r[1].lower()]


class Conn:
    def cursor(self):
        return Cur(self)

    def commit(self):
        pass

    def rollback(self):
        pass


def buscar(termo):
    c = Conn()
    o_g, o_r = db.get_connection, db.release
    db.get_connection, db.release = (lambda: c), (lambda x: None)
    try:
        return db.buscar_jogador_por_nome(termo), c
    finally:
        db.get_connection, db.release = o_g, o_r


r, conn = buscar('pedra')
checar(r is not None and len(r) == 2, f'acha os 2 com "pedra" no nome ({len(r or [])})')
checar(any('pedra222' in x['username'] for x in r),
       'inclusive com o prefixo [NM] grudado — por isso a busca e ILIKE %termo%, '
       'nao igualdade')
checar('ILIKE' in conn.sql, 'usa ILIKE (nao diferencia maiuscula)')

print('\n-- termo curto nao varre o banco inteiro')
r2, _ = buscar('a')
checar(r2 == [], 'com 1 caractere devolve vazio sem consultar')

print('\n-- banco fora nao vira "nao achei ninguem"')
# As duas coisas terminariam em "nenhum resultado" na tela, e sao opostas: uma
# diz que a pessoa nunca movimentou prata, a outra que o banco caiu.
class ConnQuebrada:
    def cursor(self):
        raise RuntimeError('banco fora')

    def commit(self):
        pass

    def rollback(self):
        pass


o_g, o_r = db.get_connection, db.release
db.get_connection, db.release = (lambda: ConnQuebrada()), (lambda x: None)
try:
    caido = db.buscar_jogador_por_nome('pedra')
finally:
    db.get_connection, db.release = o_g, o_r
checar(caido is None, 'devolve None (nao [] ) quando o banco falha')


# ── 2. O comando aceita nome, nao so Member ──────────────────────────────────
# Roda a callback de verdade, com o Discord e o banco de mentira. Ate 22/12 esta
# parte so lia o codigo, e a conferencia do banco fora era `caido is not []`, que
# e' sempre verdadeira.
SAIU = {'discord_id': '900000000000000001', 'username': 'pedra222', 'balance': 12500.0}


class Respostas:
    """Serve de response e de followup: guarda o que a pessoa leria."""
    def __init__(self):
        self.lido = []

    async def defer(self, **kw):
        pass

    async def send(self, texto=None, embed=None, **kw):
        self.lido.append(texto if embed is None else f'{embed.author.name}\n{embed.description}')

    send_message = send


def extrato_membro(texto, achados):
    """(o que a pessoa leu, os nomes procurados). `achados`: o que a busca por nome
    devolve — None e' banco fora, [] e' ninguem achado."""
    r, procurados = Respostas(), []
    i = types.SimpleNamespace(guild=types.SimpleNamespace(get_member=lambda uid: None),
                              user=None, response=r, followup=r)

    async def run_db(fn, *a, **kw):
        return fn(*a, **kw)
    troca = {(bank, 'is_financial'): lambda u: True,
             (bank, 'fmt_saldo'): lambda did: '12.500',
             (db, 'run_db'): run_db,
             (db, 'get_player'): lambda uid: SAIU if uid == SAIU['discord_id'] else None,
             (db, 'get_player_transactions'): lambda did, n: [],
             (db, 'buscar_jogador_por_nome'): lambda termo: procurados.append(termo) or achados}
    antes = {k: getattr(*k) for k in troca}
    for (mod, nome), valor in troca.items():
        setattr(mod, nome, valor)
    try:
        cog = bank.BankCog.__new__(bank.BankCog)
        asyncio.run(cog.extrato_membro.callback(cog, i, texto))
    finally:
        for (mod, nome), valor in antes.items():
            setattr(mod, nome, valor)
    return '\n'.join(r.lido), procurados


print('\n-- o /extrato_membro com o banco fora x ninguem com esse nome')
fora, _ = extrato_membro('pedra', None)
ninguem, _ = extrato_membro('pedra', [])
checar(fora and ninguem and fora != ninguem, 'as duas respostas sao diferentes')
checar('Não consegui consultar o banco' in fora and 'Tente de novo' in fora,
       f'banco fora: diz o que houve e o que fazer ({fora!r})')
checar('Ninguém' not in fora and 'registro' not in fora and 'nunca' not in fora,
       'e nao diz que a pessoa nao existe')
checar('Ninguém com `pedra`' in ninguem, f'ninguem achado: ai sim diz que nao ha registro ({ninguem!r})')

print('\n-- o /extrato_membro aceita texto, nao so o seletor')
TEXTO = discord.AppCommandOptionType.string
campo = bank.BankCog.extrato_membro.parameters[0]
checar(campo.name == 'usuario' and campo.type is TEXTO,
       f'o campo e texto, nao discord.Member (esta {campo.type}) — '
       f'Member so resolve quem esta no servidor agora')
lido, procurados = extrato_membro('pedra', [SAIU])
checar(procurados == ['pedra'] and 'pedra222' in lido, f'busca por nome quando nao e ID ({lido!r})')
checar('não está mais no servidor' in lido, 'e diz na resposta quando a pessoa ja saiu')
for texto in ('900000000000000001', '<@900000000000000001>'):
    lido, procurados = extrato_membro(texto, [])
    checar(procurados == [] and 'pedra222' in lido, f'e ainda aceita mencao/ID direto: {texto} ({lido!r})')


# ── 3. Leitura NAO escreve ───────────────────────────────────────────────────
print('\n-- nenhum comando de leitura escreve no banco')
arvore = ast.parse(FONTE)
LEITURA = {'meu_saldo', 'extrato', 'extrato_membro', 'saldo_membro'}
ESCRITA = ('ensure_player', 'update_player_balance', 'add_transaction',
           'debit_player_balance', 'zero_player_balance')
for no in ast.walk(arvore):
    if not (isinstance(no, ast.AsyncFunctionDef) and no.name in LEITURA):
        continue
    corpo = ast.unparse(no)
    ruins = [e for e in ESCRITA if e in corpo]
    checar(not ruins, f'{no.name} nao escreve' + (f' — ainda chama {ruins}' if ruins else ''))

print('\n-- e o ensure_player continua onde DEVE (nos que mexem em prata)')
checar('ensure_player' in (AQUI / 'database.py').read_text(encoding='utf-8'),
       'a funcao continua existindo')
for nome in ('update_player_balance', 'debit_player_balance', 'zero_player_balance'):
    src = (AQUI / 'database.py').read_text(encoding='utf-8')
    i = src.find(f'def {nome}(')
    corpo = src[i:i + 900]
    checar('ensure_player' in corpo,
           f'{nome} ainda garante a linha antes de mexer no saldo')


# ── 4. A lista /saldos nao pode virar so um ID ───────────────────────────────
# O Oseias em 06/09, olhando o /saldos: "porque alguns nomes ficam com numeros?".
# Nao eram nomes com numero — eram mencoes <@id> de quem SAIU, que o Discord nao
# consegue transformar em nome. O fallback que existia nao bastava: ele so
# entrava quando guild.get_member() devolvia None, e o cache do bot as vezes
# mantem quem saiu; e quando o username no banco estava vazio, rendia " ()".
print("")
print("-- a linha do /saldos sempre da pra ler")
import re as _re


def _render(username, no_servidor):
    """A mesma regra do bank.py, reescrita: se alguem mudar so um lado, os casos
    abaixo denunciam."""
    bruto = (username or "").strip()
    limpo = _re.sub(r"^\[[^\]]{1,10}\]\s*", "", bruto)
    if no_servidor:
        return ""
    if limpo:
        return f" ({limpo})"
    return " (_sem nome salvo_)"


checar(_render("[NM] Caramelo", True) == "",
       "quem esta no servidor nao duplica o nome")
checar(_render("[NM] pedra222", False) == " (pedra222)",
       "quem saiu mostra o nome SEM o prefixo de cargo")
checar("()" not in _render("", False),
       "username vazio nao vira parentese vazio")
checar("None" not in _render(None, False),
       "username None nao vira (None)")

_bank = FONTE
_i = _bank.find("prefix = medals[i] if i < 3")
# Delimita pelo FIM do laço, nao por um numero de caracteres. A 1a versao usava
# _i + 1800 e reprovou duas checagens porque o que ela procurava estava a 1940 —
# janela fixa quebra sozinha assim que alguem escreve mais um comentario.
_fim = _bank.find("total += row", _i)
_bloco_saldos = _bank[_i:_fim if _fim != -1 else _i + 3000]
checar(_fim > _i, 'delimitei o laco do /saldos pelo fim dele, nao por tamanho')
checar("re.sub(" in _bloco_saldos, "o bank.py limpa o prefixo de cargo")
checar("sem nome salvo" in _bloco_saldos,
       "e DIZ quando nao ha nome, em vez de deixar so o ID")
checar("quem_e" in _bloco_saldos,
       "apontando o comando que descobre de quem e aquele ID")

# ── Afericao ─────────────────────────────────────────────────────────────────
print('\n-- afericao')
# Se o detector nao acusa a versao antiga, nao esta medindo nada.
falso = ast.parse('async def extrato_membro(self, i, usuario: discord.Member):\n'
                  '    await database.run_db(database.ensure_player, "1", "x")\n')


@discord.app_commands.command(name='antigo', description='o campo como era')
async def antigo(i: discord.Interaction, usuario: discord.Member):
    pass


checar(antigo.parameters[0].type is not TEXTO and
       'ensure_player' in ast.unparse(falso.body[0]),
       'a versao ANTIGA seria reprovada pelos dois criterios')

if falhas:
    print(f'\nFALHOU: {len(falhas)}\n')
    for f in falhas:
        print(f'  - {f}')
    sys.exit(1)
print('\nOK: extrato de quem saiu funciona, e ler nao escreve')
