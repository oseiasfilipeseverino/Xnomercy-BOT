"""Mensagem de erro diz o que houve e o que fazer (UX-9, revisão de dezembro).

"❌ Sem permissão." e "❌ Já processado." deixavam a pessoa sem o próximo passo, e o
/registrar mostrava o erro técnico em inglês.

1. Varre os textos com ❌, ⚠️, ⛔ ou 🚫 (e o aviso à liderança) e exige um verbo que
   oriente depois do desenho: tente, peça, confira, use...
2. O erro do `except ... as e` não pode ir para uma pessoa: vai para o log.
3. Roda os comandos com o banco caindo no meio: nenhum pode dizer que a coisa não existe.

Fica de fora: print, docstring, título, nome de campo, botão e o canal de logs.
Uso:  python test_mensagens_erro.py [pasta]   (sem pasta: a deste arquivo)
"""
import ast
import asyncio
import contextlib
import inspect
import io
import itertools
import pathlib
import re
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


ERRO = re.compile(r'(❌|⚠️|⛔|🚫)\s*\S')
ORIENTA = re.compile(
    r'\b(tente|peça|use|rode|escreva|escolha|confiram?|entre|clique|mencione|cole|chame|avise|feche|'
    r'envie|adicione|remova|informe|digite|espere|corrija|arraste|abra|veja|configure|finalize|procure|'
    r'ponha|mande|crie|verifique|aprove|dê|grave|reabra|fal(e|ar) (com|por)|não precisa fazer nada|'
    r'precisa conferir|pode (clicar|rodar|tentar|corrigir|enviar))\b', re.I)
# Têm o desenho, mas não são mensagem de erro.
NAO_E_ERRO = re.compile(
    # contam o que a pessoa acabou de fazer, ou a advertência em si
    r'recusou o |^❌ (Depósito|Split) recusado\.|^❌ Confisco cancelado\.|^🚫 Cancelado\.|'
    r'ADVERTÊNCIA|^⚠️ \*\*Advertência\*\*|^⛔ Chegaram a|participação zerada|'
    # marcador ao lado do dado, botão e nome da lista
    r'⚠️ \{…\}(\n|$)|⚠️ Guild: |^(⛔|⚠️) \{…\}: \*\*|^❌ Recusar$|^🚫 Sem prata|'
    # o resto vem do _apply_member: o test_registro_dono.py roda os três caminhos
    r'^❌ (<@\{…\}>: o registro na fila falhou|O registro não foi concluído)\. \{…\}$|'
    # o que fazer vem do por_que_nao_saiu: cada caso é conferido abaixo
    r'^⚠️ O evento \*\*\{…\}\*\* \(\{…\}\) não saiu no Discord: \{…\}\.\n> \{…\}$')
ROTULO = {'title', 'name', 'label', 'emoji', 'placeholder'}
FORA = {'testes_banco.py', 'restaurar_backup.py', 'acerto_divergencias.py'}   # ferramentas, não vão ao Discord
LOG = {'print', 'log_channel', '_log', '_alert_once'}      # log do servidor e canal de logs
# /diag_albion existe para mostrar o erro. O on_error manda o cru ao canal de logs; a resposta dele é rodada abaixo.
DIAGNOSTICO = {'_sondar', 'on_error'}


def textos(no, nomes):
    """Os textos que a expressão pode virar, com {…} no que só se sabe na hora; [] se não for texto."""
    if isinstance(no, ast.Constant):
        return [no.value] if isinstance(no.value, str) else []
    if isinstance(no, ast.Name):
        return nomes.get(no.id, [])
    if isinstance(no, ast.IfExp):
        return textos(no.body, nomes) + textos(no.orelse, nomes)
    if isinstance(no, ast.JoinedStr):
        partes = [[v.value] if isinstance(v, ast.Constant) else textos(v.value, nomes) or ['{…}'] for v in no.values]
    elif isinstance(no, ast.BinOp) and isinstance(no.op, ast.Add):
        a, b = textos(no.left, nomes), textos(no.right, nomes)
        if not a and not b:
            return []
        partes = [a or ['{…}'], b or ['{…}']]
    else:
        return []
    return [''.join(p) for p in itertools.product(*partes)]


def nome_da_chamada(no):
    return getattr(no.func, 'attr', None) or getattr(no.func, 'id', '')


def varrer(arvore):
    """([(linha, texto de erro)], [(linha, trecho)] com o erro técnico fora do log)."""
    achados, crus = [], []
    constantes = {n.targets[0].id: textos(n.value, {}) for n in arvore.body
                  if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}

    def usa(no, erros):
        return any(isinstance(n, ast.Name) and n.id in erros for n in ast.walk(no))

    def andar(no, erros, nomes):
        if isinstance(no, ast.Raise) or (isinstance(no, ast.Call) and nome_da_chamada(no) in LOG):
            return
        if isinstance(no, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if getattr(no, 'name', '') in DIAGNOSTICO:
                return
            corpo = no.body
            if corpo and isinstance(corpo[0], ast.Expr) and isinstance(corpo[0].value, ast.Constant):
                corpo = corpo[1:]           # docstring
            if isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nomes = dict(constantes)
                for n in ast.walk(no):      # situacao = 'a' if x else 'b': vale o texto dos dois lados
                    if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name):
                        nomes[n.targets[0].id] = nomes.get(n.targets[0].id, []) + textos(n.value, constantes)
            for f in corpo:
                andar(f, erros, nomes)
            return
        if isinstance(no, ast.Assign) and getattr(no.targets[0], 'attr', None) in ROTULO:
            return
        if isinstance(no, ast.ExceptHandler) and no.name:
            erros = erros | {no.name}
        # str(e), repr(e), type(e) ou {e...} fora do log: alguém vai ler
        if ((isinstance(no, ast.Call) and nome_da_chamada(no) in ('str', 'repr', 'type') or
             isinstance(no, ast.FormattedValue)) and usa(no, erros)):
            crus.append((no.lineno, ast.unparse(no)))
        ts = textos(no, nomes) if not isinstance(no, ast.Name) else []
        if ts:
            achados.extend((no.lineno, t) for t in dict.fromkeys(ts) if ERRO.search(t))
            dentro(no, erros, nomes)
            return
        if isinstance(no, ast.Call):
            andar(no.func, erros, nomes)
            for i, a in enumerate(no.args):
                if nome_da_chamada(no) == 'alertar_financeiro' and i == 2:      # vai para a liderança
                    achados.extend((a.lineno, '⚠️ ' + t) for t in dict.fromkeys(textos(a, nomes)))
                    dentro(a, erros, nomes)
                elif not (nome_da_chamada(no) in ('add_lista', 'alertar_financeiro') and i == 1):   # título
                    andar(a, erros, nomes)
            for k in no.keywords:
                if k.arg not in ROTULO:
                    andar(k.value, erros, nomes)
            return
        for f in ast.iter_child_nodes(no):
            andar(f, erros, nomes)

    def dentro(no, erros, nomes):
        """O que o texto traz de fora: {...} e + f(...). Os pedaços fixos já foram lidos juntos."""
        for f in ast.iter_child_nodes(no):
            if not isinstance(f, ast.Constant):
                (dentro if isinstance(f, (ast.JoinedStr, ast.BinOp, ast.IfExp)) else andar)(f, erros, nomes)

    andar(arvore, frozenset(), {})
    return achados, crus


def sem_o_que_fazer(t):
    return not NAO_E_ERRO.search(t) and not ORIENTA.search(t, ERRO.search(t).start())


pasta = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).parent
vistos, sem_saida, tecnicos = 0, [], []
for f in sorted(pasta.glob('*.py')):
    if f.name.startswith('test_') or f.name in FORA:
        continue
    achados, crus = varrer(ast.parse(f.read_text(encoding='utf-8')))
    tecnicos += [f'{f.name}:{linha} {t}' for linha, t in crus]
    vistos += len(achados)
    sem_saida += [f'{f.name}:{linha} {t!r}' for linha, t in achados if sem_o_que_fazer(t)]

print('\n-- o que houve + o que fazer')
checar(vistos > 100, f'a varredura lê as mensagens de erro do bot ({vistos})')
checar(not sem_saida, f'toda mensagem de erro orienta ({len(sem_saida)} sem saída)')
for s in sem_saida:
    print('        ' + s)

print('\n-- o erro técnico fica no log')
checar(not tecnicos, f'nenhum texto leva o erro do except para uma pessoa ({len(tecnicos)})')
for s in tecnicos:
    print('        ' + s)

print('\n-- aferição')
velho = '''
async def f(self, interaction):
    """❌ docstring não conta"""
    try:
        print('❌ log não conta')
    except Exception as e:
        print(f'log: {e!r}')
        await interaction.response.send_message(f'❌ Erro: {e}', ephemeral=True)
        await interaction.response.send_message(f'✅ Feitos: 2 · ❌ falharam: {nome} ({type(e).__name__})')
        await interaction.followup.send('❌ Tente de novo. ' + str(e))
        await alertar_financeiro(guild, 'Título', f'Tente de novo. {e!r}')
        return str(e)
    situacao = 'Tente de novo.' if x else 'Ficou preso.'
    await interaction.response.send_message('❌ Sem ' + 'permissão.', ephemeral=True)
    await interaction.followup.send(f'❌ Falhou. {situacao}')
    await alertar_financeiro(guild, 'Título não conta', 'Falhou de novo.')
    embed = discord.Embed(title='❌ Título não conta')
    embed.title = f'❌ Recusado {x}'
'''
achados, crus = varrer(ast.parse(velho))
ruins = [t for _, t in achados if sem_o_que_fazer(t)]
checar(ruins == ['❌ Erro: {…}', '✅ Feitos: 2 · ❌ falharam: {…} ({…})', '❌ Sem permissão.', '❌ Falhou. Ficou preso.',
                 '⚠️ Falhou de novo.'] and len(crus) == 6, f'o jeito antigo seria acusado ({ruins}, {crus})')

# ── o comando de verdade, com o banco caindo no meio da consulta ──────────────
# "Nenhum saldo registrado." com o banco fora diz uma coisa que não aconteceu.
import discord

import bank
import database
import events
import main
import market
import permissions
import regear
import scheduled_events
import tickets
import view_utils
import welcome


class RespostaDoDiscord:
    def __init__(self, status): self.status, self.reason = status, ''


print('\n-- evento que não saiu no Discord')
for erro in (discord.NotFound(RespostaDoDiscord(404), ''), discord.Forbidden(RespostaDoDiscord(403), ''),
             discord.HTTPException(RespostaDoDiscord(400), ''), RuntimeError('fora do ar')):
    motivo, saida = scheduled_events.por_que_nao_saiu(erro)
    checar(motivo and ORIENTA.search(saida), f'{type(erro).__name__}: {motivo}. {saida}')


class ConexaoQueCai:
    def cursor(self): return self
    def execute(self, *a): raise RuntimeError('network error 42')
    def rollback(self): pass


class Interacao:
    def __init__(self):
        self.ditos, self.command = [], types.SimpleNamespace(name='teste')
        self.user = types.SimpleNamespace(id=9, display_name='Ana', mention='<@9>', send=None)
        self.guild, self.channel = types.SimpleNamespace(id=1), types.SimpleNamespace(id=2)
        it = self

        class Resposta:
            feito = False
            def is_done(self): return self.feito
            async def defer(self, **k): self.feito = True

            async def send_message(self, texto=None, **k):
                self.feito = True
                it.ditos.append(texto)

        class Depois:
            async def send(self, texto=None, embed=None, **k):
                it.ditos.append(texto if embed is None else ' '.join(
                    [embed.title or '', embed.description or ''] + [f.value for f in embed.fields]))
        self.response, self.followup = Resposta(), Depois()

    async def delete_original_response(self): pass


def usar(cog, comando, *a):
    """(o que a pessoa leu, o que saiu no log de erros), com o tratador geral do bot."""
    it = Interacao()

    async def rodar():
        try:
            await getattr(cog, comando).callback(cog.__new__(cog), it, *a)
        except Exception as e:                  # é o que o discord.py faz com o erro do comando
            await main.on_app_command_error(it, e)
    with contextlib.redirect_stderr(io.StringIO()) as log:
        asyncio.run(rodar())
    return ' '.join(it.ditos), log.getvalue()


print('\n-- banco fora: a resposta não diz que a coisa não existe')
database.get_connection, database.release = ConexaoQueCai, lambda c: None
permissions.has_permission = tickets.is_financial = welcome.is_financial = lambda *a: True
NEGA = re.compile(r'nenhum|não encontrad|não tem alerta|sem preço|não existe|criado', re.I)


def com_banco_fora(cog, comando, *a):
    lido, log = usar(cog, comando, *a)
    checar(ORIENTA.search(lido) and not NEGA.search(lido) and 'network error' not in lido,
           f'/{comando}: diz que falhou e o que fazer ({lido!r})')
    checar('network error 42' in log, f'/{comando}: o erro técnico sai no log de erros')
for caso in ((bank.BankCog, 'saldos'), (market.MarketCog, 'preco', 'Espada'),
             (tickets.TicketsCog, 'arquivar'), (welcome.WelcomeCog, 'ver_permissoes')):
    com_banco_fora(*caso)
with contextlib.redirect_stderr(io.StringIO()):
    sugestoes = asyncio.run(market.MarketCog._item_autocomplete(None, Interacao(), 'Espada'))
checar(sugestoes == [], f'a lista de sugestões fica vazia, sem quebrar ({sugestoes})')
print('   o banco cai depois de achar o item:')
market._search_items = lambda *a, **k: [('T8_2H_SWORD', 'Espada', 8)]
com_banco_fora(market.MarketCog, 'preco', 'Espada')

print('\n-- comando ou botão que quebra no meio')
for ja_respondeu in (False, True):
    for nome, tratador in (('comando', main.on_app_command_error),
                           ('botão', lambda i, e: view_utils.LoggedView.on_error(None, i, e, None))):
        it = Interacao()
        it.response.feito = ja_respondeu
        with contextlib.redirect_stderr(io.StringIO()) as log:
            asyncio.run(tratador(it, RuntimeError('boom 42')))
        lido = ' '.join(it.ditos)
        checar(ORIENTA.search(lido) and 'boom' not in lido, f'{nome}: diz o que fazer ({lido!r})')
        # Pode ser um /pagar_saldo que já pagou: "tente de novo" sozinho pagaria em dobro.
        checar(nome == 'botão' or 'antes de tentar de novo' in lido, f'{nome}: não manda só repetir')
        checar('boom 42' in log.getvalue(), f'{nome}: o erro técnico sai no log de erros ({log.getvalue()!r})')

# Formulário não tinha tratador: com o banco fora, ficava no "pensando..." e mais nada.
print('\n-- formulário que quebra no meio')
events.can_manage_events = lambda u: True


async def enviar_formulario(classe, *args, **campos):
    it, m = Interacao(), classe(*args)
    it.user.voice = types.SimpleNamespace(channel=object())
    for campo, valor in campos.items():
        getattr(m, campo)._value = valor
    # O caminho do discord.py: on_submit e, se quebrar, on_error. A 2.7 pede mais um argumento.
    extra = [{}] if 'resolved' in inspect.signature(m._scheduled_task).parameters else []
    await m._scheduled_task(it, [], *extra)
    return ' '.join(it.ditos)
for classe, args, campos in ((events.CreateEventModal, (), {'nome': 'ZvZ'}),
                             (regear.TrashModal, (5,), {'item': 'Bota', 'tier': '7.0', 'qtd': '1'}),
                             (regear.BuildLivreModal, (5,), {'build': 'Martelo', 'tier': '7.0'}),
                             (regear.RecusarModal, (5,), {'motivo': 'sem print'})):
    with contextlib.redirect_stderr(io.StringIO()) as log:
        lido = asyncio.run(enviar_formulario(classe, *args, **campos))
    checar(ORIENTA.search(lido) and 'network' not in lido and 'network error 42' in log.getvalue(),
           f'{classe.__name__}: diz o que fazer, e o erro sai no log ({lido!r})')

# Sem o cargo de entrada, quem chega não vê canal nenhum: o aviso tem de dizer como arrumar.
print('\n-- cargo de entrada não aplicado')


class Cargo:
    def __init__(self, name, pos): self.name, self.pos = name, pos
    def __ge__(self, outro): return self.pos >= outro.pos


async def recusado(*a, **k):
    raise discord.Forbidden(types.SimpleNamespace(status=403, reason='x'), 'Missing Permissions')


async def alerta(guild, titulo, detalhe):
    avisos.append(detalhe)

welcome.alertar_financeiro = alerta
for caso, cargos in (('cargo apagado', []), ('cargo acima do bot', [Cargo('Forasteiro', 9)]),
                     ('bot sem permissão', [Cargo('Forasteiro', 1)])):
    avisos = []
    novato = types.SimpleNamespace(display_name='Bia', roles=[], add_roles=recusado, guild=types.SimpleNamespace(
        roles=cargos, me=types.SimpleNamespace(top_role=Cargo('Bot', 5))))
    cog = welcome.WelcomeCog.__new__(welcome.WelcomeCog)
    with contextlib.redirect_stderr(io.StringIO()):
        asyncio.run(cog._dar_cargo_de_entrada(novato))
    motivo = ''.join(avisos).partition('\n\n')[0]
    checar(ORIENTA.search(motivo) and 'Missing' not in motivo, f'{caso}: {motivo!r}')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: mensagem de erro diz o que houve e o que fazer')
