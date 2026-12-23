"""Textos que o membro e a staff veem no Discord, com acento (UX-8, revisão de dezembro).

A DM semanal de energia chegava como "Cobranca Semanal... Ola, voce tem uma
divida", e todo evento dizia "Digite o numero do slot". Este teste varre os textos
do bot (o que vai para o Discord: mensagens, embeds, descrições de comando) atrás
de palavras que em português sempre levam acento.

Fica de fora: print (log), docstring, SQL e texto sem espaço (chave de config, nome
de coluna). Uso:  python test_acentos.py [pasta]   (sem pasta: a deste arquivo)
"""
import ast
import pathlib
import re
import sys

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


# Sempre erradas sem acento (palavras soltas) e terminações que sempre levam acento.
SEM_ACENTO = ('nao voce voces numero numeros topico topicos divida cobranca ola tambem ja ate so mao '
              'inscricoes conferencia participacao historico invalido valido ninguem alguem entao estao '
              'padrao relatorio periodo horario automatico lideranca seguranca saido espaco proximo '
              'proxima ultimo ultima minimo maximo comeca pagina codigo usuario apos porem sera tera '
              'experiencia transferencia deposito liquido credito debito media servico preco precos').split()
PALAVRA = re.compile(r'(?<![\w\u00C0-\u017F])(' + '|'.join(SEM_ACENTO) + r')(?![\w\u00C0-\u017F])', re.I)
TERMINACAO = re.compile(r'(?<![\w\u00C0-\u017F])[a-z]+(cao|coes|avel|ivel)(?![\w\u00C0-\u017F])|\bas %H', re.I)
SQL = re.compile(r'\b(SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|WHERE|FROM)\b')
PLACEHOLDER = re.compile(r'\{[^{}]*\}')
ITALICO = re.compile(r'(?<!\w)_|_(?!\w)')       # "_Ninguem fechou ainda._": o traço escondia a palavra
FORA ={'testes_banco.py', 'restaurar_backup.py', 'acerto_divergencias.py'}   # ferramentas, não vão ao Discord


def textos(arquivo):
    """(linha, texto) de cada string do arquivo que pode ir para o Discord."""
    arvore = ast.parse(arquivo.read_text(encoding='utf-8'))
    pular, campo = set(), set()                 # campo: nome de campo do embed vale mesmo com uma palavra só
    for no in ast.walk(arvore):
        if isinstance(no, ast.Call) and getattr(no.func, 'attr', '') == 'add_field':
            campo.update(id(k.value) for k in no.keywords)
        if isinstance(no, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and no.body:
            b = no.body[0]
            if isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant):
                pular.add(id(b.value))
        if isinstance(no, ast.Call) and isinstance(no.func, ast.Name) and no.func.id == 'print':
            pular.update(id(s) for s in ast.walk(no))
    for no in ast.walk(arvore):
        if isinstance(no, ast.Constant) and isinstance(no.value, str) and id(no) not in pular:
            s = no.value
            if (' ' in s.strip() or id(no) in campo) and not SQL.search(s):
                yield no.lineno, ITALICO.sub(' ', PLACEHOLDER.sub(' ', s))


pasta = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).parent
vistos, achados, jogador = 0, [], []
for f in sorted(pasta.glob('*.py')):
    if f.name.startswith('test_') or f.name in FORA:
        continue
    for linha, s in textos(f):
        vistos += 1
        if re.search(r'\bjogador', s, re.I):
            jogador.append(f'{f.name}:{linha}')
        ruins = {m.group(0) for m in PALAVRA.finditer(s)} | {m.group(0) for m in TERMINACAO.finditer(s)}
        if ruins:
            achados.append(f'{f.name}:{linha} {sorted(ruins)}')

checar(vistos > 500, f'a varredura lê os textos do bot ({vistos})')
checar(not achados, f'nenhum texto sem acento ({len(achados)}: {achados[:6]})')
# Um termo só (UX-11): "player" em lista, conta e resultado; "membro" sobre estar na guild.
checar(not jogador, f'nenhum texto diz "jogador" ({len(jogador)}: {jogador})')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: textos com acento')
