"""
auto_purge.py — Detecta membros que sairam da guild no Albion
Checa todos com [NM] no nick a cada 6 horas via Albion API.
Adiciona Amigo, remove Membro, troca [NM] por [AMG].
Também liga cada conta do Discord ao personagem e avisa o recrutador de quem falta.
"""

import cores
import asyncio
import json
import re
import sys
import time
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
import discord
from discord.ext import commands, tasks
import requests

import database
from discord_utils import LIM_DESCRICAO, SEM_MENCOES, alertar_financeiro, caber, log_channel, sem_derrubar
from energy_notifications import _palavras
import config

ALBION_API = 'https://gameinfo.albiononline.com/api/gameinfo'
GUILD_NAME = 'XnoMercy'
ROLE_MEMBRO = 'Membro'
ROLE_AMIGO = 'Amigo'
CHECK_INTERVAL = 21600  # 6 horas

# Trava de seguranca: se a API devolver uma lista pequena demais, e quase certo
# que foi resposta incompleta/glitch da Albion, nao que a guild inteira saiu.
# Sem isso, um `[]` vindo da API rebaixava TODO MUNDO com [NM] de uma vez
# (tira cargo Membro, poe Amigo e renomeia pra [AMG]) — estrago enorme e
# chato de desfazer na mao, membro por membro.
def _sem_acento(s):
    """"Montanhá" -> "Montanha". Nome de conta do Albion e' ASCII, mas o apelido do
    Discord as vezes vem com acento — sem normalizar, a comparacao com a API falhava
    e a pessoa era rebaixada por engano."""
    if not s:
        return s
    return ''.join(c for c in unicodedata.normalize('NFD', s)
                   if unicodedata.category(c) != 'Mn')


# Quantas verificacoes CONSECUTIVAS alguem precisa aparecer como fora da guild antes
# de ser rebaixado. Com o ciclo de 6h, 2 significa ~6h de ausencia confirmada.
#
# Existe porque a API do Albion devolve resposta INCOMPLETA de vez em quando: um
# membro foi rebaixado estando na guild (verificado consultando a API na mao logo
# depois — ele estava lá, entre 99 membros). Uma resposta faltando 1 pessoa passa por
# qualquer trava de volume, entao a unica defesa real e' nao agir na primeira vez.
STRIKES_TO_PURGE = 2

MIN_MEMBERS_SANITY = 5

# Último resumo de quem falta ligar, no guild_config: {"dia": "2026-12-28", "quem": [casos]}.
# No banco, e não na memória: cada reinício do bot mandaria tudo de novo.
FALTA_LIGAR = 'falta_ligar'


def _lista_completa(tamanho_lista, contagem_oficial):
    """A lista de membros da API veio inteira? Sem isso ninguém é rebaixado.

    Ate' a revisao de dezembro (BUG-E3) a pergunta so' era feita quando mais de
    30% sairiam de uma vez: uma lista faltando 20% dos nomes, duas vezes
    seguidas, rebaixava esses 20%. Limpeza de verdade continua passando: em 06/10
    a lideranca tirou ~90 de uma vez, e a API respondia 101 nomes pra uma guild
    de 97 membros oficiais.

    Falha da API que preocupa e' a resposta PARCIAL (lista curta). A contagem
    oficial vem de outra rota (/guilds/{id}, rapida) — lista do tamanho dela
    nao e' resposta pela metade. Folga de 3 (ou 3%): as duas rotas nao
    atualizam no mesmo instante. Sem contagem, nao da pra saber: False.
    """
    if not contagem_oficial or contagem_oficial < MIN_MEMBERS_SANITY:
        return False
    return tamanho_lista >= contagem_oficial - max(3, round(contagem_oficial * 0.03))

# Quao parecido um apelido do Discord precisa ser de um nome da guild pra ser
# tratado como "e a mesma pessoa, so escreveu diferente". Calibrado contra os
# 171 membros reais em 19/08/2026: neste valor os quatro casos do log (aqui com
# nomes inventados: Tempesta/Tmpasta, LoboCinza/LoboCiinza,
# EstrelinhaXyz/Estrelinhaxyz, Montanha/Montanh4) sao reconhecidos, e nenhum
# nome de quem saiu de verdade e aproximado por engano.
SEMELHANCA_MINIMA = 0.78


def _parecido_na_guild(candidatos, membros_albion, nomes_originais):
    """Alguem na guild tem nome PARECIDO com esse apelido? Devolve o nome ou None.

    Este e o coracao da correcao de 19/08/2026. O bot comparava o apelido do
    Discord com a lista da guild e, nao achando, concluia "saiu da guild". Mas
    "nao achei" tem DUAS causas que parecem identicas:

        1. a pessoa saiu mesmo
        2. o apelido do Discord nao e' igual ao nome no Albion

    A causa 2 e' comum e PERMANENTE — e por ser permanente, o sistema de strikes
    nao protege: a pessoa leva strike todo ciclo ate ser rebaixada. Foi o que
    aconteceu, com os nomes no log provando (aqui, inventados com a mesma diferenca):

        Discord "Tempesta"   ->  Albion "Tmpasta"
        Discord "LoboCinza"  ->  Albion "LoboCiinza"

    Os dois estavam na guild o tempo todo (conferido: a API devolve os 171
    membros e ambos estao la). Perderam o cargo por uma letra de diferenca.

    O corte foi CALIBRADO contra a guild real (171 nomes da API), nao chutado:
    0.78 acerta os quatro casos que o log registrou e nao aproxima ninguem que
    saiu de verdade. Acima de 0.80 o Tempesta/Tmpasta escapa (semelhanca 0.80);
    abaixo de 0.70 nao foi testado e nao vale arriscar.
    """
    import difflib
    for c in candidatos:
        perto = difflib.get_close_matches(c.lower(), membros_albion, n=1, cutoff=SEMELHANCA_MINIMA)
        if perto:
            return nomes_originais.get(perto[0], perto[0])
    return None


def _situacao(candidatos, confiavel, nomes_albion):
    """(situação, nome parecido) de um apelido diante da lista da API. Só 'ausente'
    pode levar a rebaixamento; em 'na guild', 'sem conferir' e 'parecido' o cargo fica."""
    # Testa todos os candidatos (cru, sem emoji, etc).
    if any(c.lower() in nomes_albion for c in candidatos):
        return 'na guild', None
    # Se o apelido nao permite isolar um nome de conta plausivel, NAO rebaixa:
    # apelido decorado nao e' prova de que a pessoa saiu da guild.
    if not confiavel:
        return 'sem conferir', None
    # Alguem na guild com nome PARECIDO: quase certamente e' o apelido do Discord
    # que esta diferente do nome no Albion (uma letra a mais), nao saida da guild.
    # As faltas seguidas nao protegem disso: a divergencia e' PERMANENTE, e a pessoa
    # levava falta todo ciclo ate cair.
    parecido = _parecido_na_guild(candidatos, nomes_albion, nomes_albion)
    return ('parecido', parecido) if parecido else ('ausente', None)


def decidir_purge(nomes_albion, gente, faltas, oficial):
    """Quem rebaixar, sem Discord, banco nem API: ([ids], '') ou ([], motivo de não decidir).

    nomes_albion: {minúsculo: nome} da API; gente: [(id, candidatos, confiavel)];
    faltas: {id: verificações seguidas ausente, já com esta}; oficial: total de
    membros da guild pela outra rota (None se ela não respondeu)."""
    if not _lista_completa(len(nomes_albion), oficial):
        return [], (f'a lista de membros da API veio com {len(nomes_albion)} nomes, mas a guild '
                    f'tem {oficial} membros' if oficial
                    else 'não deu pra conferir o total de membros da guild na API')
    return [i for i, candidatos, confiavel in gente
            if faltas.get(i, 0) >= STRIKES_TO_PURGE
            and _situacao(candidatos, confiavel, nomes_albion)[0] == 'ausente'], ''


def _nome_no_jogo(m):
    """O apelido sem tag e sem emoji, em minúsculo; '' se não é uma palavra só ("Lobo Mau" não é "Lobo")."""
    palavras = _palavras(m.nick or m.display_name)
    return next(iter(palavras)) if len(palavras) == 1 else ''


def _vinculos_certos(membros, membro_role, nomes_albion):
    """[(discord_id, personagem)] de quem dá para ligar sem perguntar (SEG-12).

    Só quando não há dúvida: tem o cargo Membro, o apelido sem a tag e sem emoji é, por
    inteiro, o nome de alguém da guild, e mais ninguém no servidor usa esse nome. A tag não
    importa: exigir [NM] deixava de fora a liderança e quem tirou a tag (V3-11). Os outros
    ficam sem vínculo e entram em quem_falta_ligar."""
    nomes = {m.id: _nome_no_jogo(m) for m in membros if not m.bot}
    usados = Counter(nomes.values())
    return [(str(m.id), nomes_albion[nomes[m.id]]) for m in membros
            if not m.bot and membro_role in m.roles
            and nomes[m.id] in nomes_albion and usados[nomes[m.id]] == 1]


def _hoje():
    """O dia em Brasília: '2026-12-28'."""
    return datetime.now(timezone(timedelta(hours=-3))).strftime('%Y-%m-%d')


def quem_falta_ligar(membros, membro_role, nomes_albion, vinculos, sem_conferir=(), divergentes=(),
                     falharam=(), sumidos=()):
    """O que só uma pessoa resolve (C-04): [(título, o que fazer, casos, casos por linha)].

    Caso é (chave, texto); pela chave se sabe se já estava no aviso anterior. `sumidos`: ids
    de quem o ciclo já está tirando sozinho, que não precisam de ninguém."""
    gente = [m for m in membros if not m.bot]
    registro = {m.id: vinculos.get(str(m.id), '') for m in gente}
    ligados = {nome.lower() for nome in vinculos.values()}
    donos = {}
    for m in gente:
        donos.setdefault(_nome_no_jogo(m), []).append(m)

    def pista(m):
        if registro[m.id]:
            return f'{m.mention} (no registro é `{registro[m.id]}`)'
        return m.mention + ('' if membro_role in m.roles else ' (sem o cargo Membro)')

    com_outro_nome = {real.lower() for _, _, real in divergentes}
    faltam = [(chave, nome) for chave, nome in sorted(nomes_albion.items())
              if chave not in ligados and chave not in com_outro_nome]
    achados = [('jogo:' + chave, f'`{nome}`: ' + ' ou '.join(pista(m) for m in donos[chave]))
               for chave, nome in faltam if chave in donos]
    perdidos = [('jogo:' + chave, f'`{nome}`') for chave, nome in faltam if chave not in donos]

    com_aviso = {m.id for m, *_ in (*sem_conferir, *divergentes, *falharam)}
    fora = [(f'membro:{m.id}', m.mention + (
                f': no registro é `{registro[m.id]}`, que não está na guild' if registro[m.id]
                else ': sem registro, e o apelido não é o nome de ninguém da guild'))
            for m in gente
            if membro_role in m.roles and m.id not in com_aviso and m.id not in sumidos
            and registro[m.id].lower() not in nomes_albion and _nome_no_jogo(m) not in nomes_albion]
    apelidos = [(f'apelido:{m.id}:{escrito}', f'{m.mention}: o apelido diz **{escrito}**, na guild é **{real}**')
                for m, escrito, real in divergentes]
    apelidos += [(f'apelido:{m.id}:{escrito}', f'{m.mention}: não dá para comparar **{escrito}** com a lista da guild')
                 for m, escrito in sem_conferir]
    secoes = [
        ('na guild do jogo sem registro, e dá para saber quem é',
         'Confira se é a pessoa e use `/registrar`.', achados, 1),
        ('na guild do jogo que não achei no Discord',
         'Veja quem é no jogo e use `/registrar`. Sem registro, o regear não é conferido sozinho e a '
         'advertência não chega por DM.', perdidos, 8),
        ('com o cargo Membro que não achei na guild do jogo',
         'Se saiu, tire o cargo. Se está na guild com outro nome, use `/registrar`.', fora, 1),
        ('com apelido diferente do nome no jogo',
         'Ninguém perdeu o cargo. O `/registrar` acerta o apelido e o registro.', apelidos, 1),
        ('fora da guild e ainda com o cargo Membro',
         'O bot tenta tirar de novo a cada 6 horas.',
         [(f'cargo:{m.id}', f'{m.mention}: {motivo}') for m, motivo in falharam], 1),
    ]
    return [secao for secao in secoes if secao[2]]


def _texto_do_resumo(secoes, antes):
    """(texto, chaves que couberam nele). Quem não estava em `antes` vem primeiro, com 🆕."""
    linhas, chaves_da = [], {}
    for titulo, como, casos, por_linha in secoes:
        casos = sorted(casos, key=lambda caso: caso[0] in antes)
        linhas += ['', f'**{len(casos)} {titulo}**', como]
        for i in range(0, len(casos), por_linha):
            juntos = casos[i:i + por_linha]
            linha = '• ' + ', '.join(('🆕 ' if antes and chave not in antes else '') + texto
                                     for chave, texto in juntos)
            chaves_da[linha] = [chave for chave, _ in juntos]
            linhas.append(linha)
    texto = caber(linhas[1:], LIM_DESCRICAO - 80, lambda fora: '', corta_em=chaves_da.__contains__)
    mostrados = {chave for linha in texto.split('\n') for chave in chaves_da.get(linha, ())}
    fora = sum(map(len, chaves_da.values())) - len(mostrados)
    return texto + (f'_… e mais {fora}: saem no próximo aviso._' if fora else ''), mostrados


class AutoPurgeCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.purge_check_task.start()

    def cog_unload(self):
        self.purge_check_task.cancel()

    def _get_guild(self):
        return config.get_home_guild(self.bot)

    def _buscar(self, url, timeout, rotulo, tentativas=3):
        """GET com repetição.

        A API do Albion dá timeout com frequência a partir do Railway, e isso foi
        CONFIRMADO por medição em 16/08/2026: do PC do Oseias a mesma URL volta em
        0,42s enquanto o Railway registra ReadTimeout no mesmo minuto. É a origem
        da chamada que pesa (datacenter x residencial), não o User-Agent — essa
        hipótese foi testada e descartada, ver config.ALBION_USER_AGENT.

        A repetição não conserta bloqueio por origem, mas cobre oscilação normal
        de API pública, e uma tentativa só fazia o ciclo inteiro desistir.
        """
        ultimo = None
        for n in range(1, tentativas + 1):
            try:
                r = requests.get(url, timeout=timeout,
                                 headers={'User-Agent': config.ALBION_USER_AGENT})
                if r.ok:
                    return r.json()
                ultimo = f'HTTP {r.status_code}'
            except Exception as e:
                ultimo = e
            if n < tentativas:
                time.sleep(2 * n)          # 2s, 4s
        print(f'[auto_purge] {rotulo} falhou em {tentativas} tentativas: {ultimo!r}', file=sys.stderr)
        return None

    def _get_albion_guild_id(self):
        """O id da guild no Albion NUNCA muda, então fica salvo no guild_config.

        Antes era buscado a cada ciclo, e essa busca era justamente a que dava
        timeout — o auto-purge desistia antes de começar, sempre, e ninguém
        percebia porque o único sinal era uma linha no log.
        """
        salvo = (database.get_config('albion_guild_id') or '').strip()
        if salvo:
            return salvo

        dados = self._buscar(ALBION_API + '/search?q=' + GUILD_NAME, config.ALBION_TIMEOUT, 'busca da guild')
        if not dados:
            return None
        for g in dados.get('guilds', []):
            # Comparação exata (sem acento/caixa): existem `xNoMercyx` e
            # `xNoMercyy` no jogo, e pegar a guild errada purgaria a guild toda.
            if g.get('Name', '').lower() == GUILD_NAME.lower():
                gid = g['Id']
                database.set_config('albion_guild_id', gid)
                print(f'[auto_purge] guild id descoberto e salvo: {gid}')
                return gid
        print(f'[auto_purge] nenhuma guild com o nome exato "{GUILD_NAME}"')
        return None

    def _get_contagem_oficial(self, guild_id):
        """MemberCount de /guilds/{id} — rota rapida (<1s), diferente da lista."""
        dados = self._buscar(f'{ALBION_API}/guilds/{guild_id}',
                             config.ALBION_TIMEOUT, 'contagem da guild')
        try:
            return int(dados.get('MemberCount')) if dados else None
        except (TypeError, ValueError):
            return None

    def _get_guild_members_albion(self, guild_id):
        # Timeout PROPRIO, maior. Esta rota leva 31-34s quando responde — com os
        # 40s gerais ela ficava na borda e estourava, e o auto_purge falhou os
        # dois ciclos dos ultimos 3 dias por causa disso. Ver o comentario em
        # config.ALBION_TIMEOUT_MEMBROS com a medicao das tres rotas.
        membros = self._buscar(f'{ALBION_API}/guilds/{guild_id}/members',
                               config.ALBION_TIMEOUT_MEMBROS,
                               'lista de membros')
        if membros is None:
            return None
        # {minusculo: nome como o jogo escreve}. O minusculo e' pra comparar; o
        # original e' pro aviso poder dizer "provavelmente e' TmpastA" em vez de
        # jogar "tmpasta" na cara de quem vai arrumar o apelido.
        return {m.get('Name', '').lower(): m.get('Name', '')
                for m in membros if m.get('Name')}

    def _extract_albion_nick(self, discord_member, prefixo='[NM]'):
        """Extrai o nick do Albion de um apelido "[NM] Nome". Devolve uma tupla
        (candidatos, confiavel):

          - candidatos: nomes possiveis pra comparar com a API, do mais provavel
            pro menos;
          - confiavel: False quando nao deu pra isolar um nome valido com certeza.
            Nesse caso o auto-purge NAO rebaixa — so avisa. Duvida nunca pode
            virar rebaixamento automatico.

        Muita gente decora o apelido do Discord ("[NM] Tmpasta 🏹", "[NM] Ventoz 🏃").
        A versao anterior devolvia tudo depois do "[NM] " cru, emoji incluso, entao
        "tmpasta 🏹" era comparado com a lista da API — nunca casava, e a pessoa era
        rebaixada mesmo estando na guild (falso positivo confirmado em producao:
        três pessoas perderam o cargo estando na guild). Nome de conta do Albion
        nao tem emoji nem espaco, entao aqui isolamos o primeiro trecho que se
        parece com um nome de conta de verdade.
        """
        # `prefixo` existe pro /conferir_amigos poder ler apelido "[AMG] Fulano"
        # com esta MESMA logica. Duplicar o tratamento de emoji e acento aqui foi
        # o que produziu os três falsos positivos citados acima — e um segundo
        # lugar com a mesma regra escrita de novo erraria de novo.
        nick = discord_member.nick or discord_member.display_name or ''
        if nick.startswith(prefixo + ' '):
            resto = nick[len(prefixo) + 1:].strip()
        elif nick.startswith(prefixo):
            resto = nick[len(prefixo):].strip()
        else:
            return None, False
        if not resto:
            return None, False

        primeiro = resto.split()[0] if resto.split() else ''

        candidatos = []
        for c in (resto, primeiro, _sem_acento(resto), _sem_acento(primeiro)):
            if c and c not in candidatos:
                candidatos.append(c)
        # Só os caracteres validos de nome de conta, do começo (pega emoji colado).
        for base in (resto, _sem_acento(resto)):
            m = re.match(r'[A-Za-z0-9_]+', base)
            if m and m.group(0) not in candidatos:
                candidatos.append(m.group(0))

        # CONFIANÇA (regra endurecida): só é confiável quando o primeiro pedaço do
        # apelido JÁ É, por inteiro, um nome de conta válido do Albion (letras,
        # números e underscore — sem acento, sem emoji, sem símbolo).
        #
        # A regra anterior era "algum candidato parece um nome válido", e isso era
        # fraco demais: com o apelido "[NM] Montanhá", o recorte "Montanh" parece um
        # nome válido, então o bot se dava por confiante e rebaixava — mesmo o nome
        # real dele podendo ser "Montanha"/"Montanh4". Parecer um nome válido não é
        # o mesmo que SER o nome da pessoa. Se houver qualquer caractere estranho no
        # nome, agora preferimos avisar a liderança em vez de mexer no cargo.
        confiavel = bool(re.fullmatch(r'[A-Za-z0-9_]{3,16}', primeiro))
        return candidatos, confiavel

    async def _avisar_parado(self, motivo):
        """Avisa a liderança quando o auto-purge para de rodar.

        Ficou meses caído sem ninguém saber: o único sinal era uma linha no log
        que ninguém lê. Enquanto está parado, quem sai da guild no jogo mantém o
        cargo de Membro no Discord indefinidamente.

        Avisa na 3ª falha seguida (não na 1ª — a API do Albion oscila e um
        alerta a cada oscilação vira ruído que se aprende a ignorar).
        """
        self._falhas = getattr(self, '_falhas', 0) + 1
        print(f'[auto_purge] parado ({self._falhas}x seguidas): {motivo}')
        if self._falhas != 3:
            return
        guild = self._get_guild()
        if guild:
            await alertar_financeiro(
                guild, '⚠️ Auto-purge parado',
                f'Não rodou nas últimas {self._falhas} tentativas: {motivo}.\n\n'
                'Enquanto isso, quem sai da guild no Albion continua com o cargo '
                'de **Membro** no Discord. O bot segue tentando sozinho; se amanhã ainda estiver parado, '
                'rode `/diag_albion` e avise quem cuida do bot.')

    @tasks.loop(seconds=CHECK_INTERVAL)
    async def purge_check_task(self):
        try:
            await self._um_ciclo()
        except Exception as e:
            print(f'[auto_purge] Erro: {e}', file=sys.stderr)

    async def _um_ciclo(self):
        """Lê a lista do Albion, confere cada [NM], confirma quem sumiu e só então mexe em cargo."""
        guild_id, nomes_albion = await self._ler_lista()
        if not nomes_albion:
            return
        guild = self._get_guild()
        cargos = self._cargos(guild) if guild else None
        if not cargos:
            return
        membro_role, amigo_role = cargos
        vinculos = await self._gravar_vinculos(guild, membro_role, nomes_albion)

        # 1a passada: so DECIDE quem sairia, sem alterar cargo nenhum ainda.
        gente, ausentes, sem_conferir, divergentes = await self._conferir_apelidos(
            guild, membro_role, nomes_albion, vinculos)
        cands_de = {i: candidatos for i, candidatos, _ in gente}
        saem, confirmacao, oficial = [], None, None
        if ausentes:
            saem, confirmacao, oficial, motivo = await self._confirmar_ausentes(
                guild, guild_id, nomes_albion, gente, ausentes, cands_de)
            if motivo:
                await self._avisar_parado(motivo)
                return

        self._falhas = 0
        mudaram, falharam = [], []
        if not saem:
            print(f'[auto_purge] Todos ok ({len(gente)} com [NM] checados)')
        elif await self._confirmacao_vale(guild, len(saem), confirmacao, oficial):
            for member in saem:
                erro = await self._rebaixar(member, cands_de[member.id], membro_role, amigo_role)
                if erro:
                    falharam.append((member, erro))
                else:
                    mudaram.append((member, cands_de[member.id][0]))
        if mudaram:
            await self._anunciar_saidas(guild, mudaram)

        with sem_derrubar('auto_purge: quem falta ligar'):
            await self._avisar_quem_falta(guild, guild_id, nomes_albion, oficial, quem_falta_ligar(
                guild.members, membro_role, nomes_albion, vinculos, sem_conferir, divergentes, falharam,
                {m.id for m in ausentes}))

    async def _confirmar_ausentes(self, guild, guild_id, nomes_albion, gente, ausentes, cands_de):
        """Busca a lista DE NOVO e só então conta a falta.

        Devolve ([quem sai], 2a lista, contagem oficial, motivo de não decidir).

        Pedido da liderança em 06/09: "pode rebaixar, mas deve confirmar se estamos tendo
        contato direto com a API". É o que faltava explicar dois casos de 17/08: as duas
        pessoas batiam EXATAMENTE com o nome na API e mesmo assim foram rebaixadas. Resposta
        parcial da API explica, e é o único caminho que sobrou. Por isso só falta quem sumiu
        das DUAS buscas:
          pessoa reapareceu -> ZERA o strike dela, mesmo que alguma das listas esteja pela metade
          API não responde, ou responde pela metade -> ninguém é rebaixado neste ciclo
          (conferido antes de aplicar, em _confirmacao_vale)"""
        loop = asyncio.get_event_loop()
        print(f'[auto_purge] {len(ausentes)} de {len(gente)} fora da lista da API '
              f'({len(nomes_albion)} nomes). Buscando de novo pra confirmar...')
        confirmacao = await loop.run_in_executor(None, self._get_guild_members_albion, guild_id)
        ausentes = await self._tirar_quem_reapareceu(guild, ausentes, cands_de, confirmacao)
        if not ausentes:
            return [], confirmacao, None, ''
        oficial = await loop.run_in_executor(None, self._get_contagem_oficial, guild_id)
        saem, motivo = await self._quem_sai(nomes_albion, gente, ausentes, cands_de, oficial)
        return saem, confirmacao, oficial, motivo

    async def _ler_lista(self):
        """(id da guild, {minusculo: nome original} da API). Sem lista que preste, avisa e devolve None nela.

        O `in` funciona no dict (testa a chave), e o original serve pro aviso de apelido
        divergente dizer o nome como o jogo escreve.

        run_in_executor: requests.get e' SINCRONO. Chamado direto aqui, ele congelava o bot
        INTEIRO (nenhum comando respondia, ninguem conseguia entrar em slot de evento) por
        ate 15-20s a cada ciclo — e isso nao e' teorico: o log de producao ja mostrou "Read
        timed out (read timeout=15)" exatamente aqui."""
        loop = asyncio.get_event_loop()
        guild_id = await loop.run_in_executor(None, self._get_albion_guild_id)
        if not guild_id:
            await self._avisar_parado('não consegui descobrir o id da guild')
            return None, None
        nomes_albion = await loop.run_in_executor(None, self._get_guild_members_albion, guild_id)
        if nomes_albion is None:
            await self._avisar_parado('a API do Albion não respondeu')
            return guild_id, None
        # Resposta vazia/curta demais = glitch da API, nao guild dissolvida.
        if len(nomes_albion) < MIN_MEMBERS_SANITY:
            print(f'[auto_purge] ABORTADO: API devolveu so {len(nomes_albion)} membro(s) — '
                  f'resposta suspeita, nada foi alterado.')
            return guild_id, None
        return guild_id, nomes_albion

    def _cargos(self, guild):
        """(Membro, Amigo), ou None se um deles não existe no servidor."""
        membro_role = discord.utils.get(guild.roles, name=ROLE_MEMBRO)
        amigo_role = discord.utils.get(guild.roles, name=ROLE_AMIGO)
        if not membro_role:
            print('[auto_purge] Role Membro nao encontrada')
            return None
        if not amigo_role:
            print(f'[auto_purge] Role {ROLE_AMIGO} nao encontrada — crie no Discord')
            return None
        return membro_role, amigo_role

    async def _gravar_vinculos(self, guild, membro_role, nomes_albion):
        """Liga quem dá para ligar sem dúvida e devolve {discord_id: personagem} de todo mundo.

        Não gravar passa: tenta de novo na próxima volta. Não conseguir LER para o ciclo: o
        registro segura quem está na guild com outro apelido, e sem ele a pessoa cairia."""
        try:
            novos = await database.run_db(
                database.vincular_quem_falta,
                _vinculos_certos(guild.members, membro_role, nomes_albion))
            if novos:
                print(f'[auto_purge] {novos} vínculo(s) Discord -> personagem gravado(s)')
        except Exception as e:
            print(f'[auto_purge] vínculos não gravados: {e!r}', file=sys.stderr)
        return await database.run_db(database.personagens_vinculados)

    async def _conferir_apelidos(self, guild, membro_role, nomes_albion, vinculos):
        """Compara cada [NM] com a lista do Albion, sem mexer em cargo.

        Devolve (gente, ausentes, sem conferir, divergentes):
          gente         [(id, candidatos, confiavel)] de todos os conferidos
          ausentes      [membro] fora da lista
          sem conferir  [(membro, apelido)] cujo apelido não dá pra comparar
          divergentes   [(membro, apelido, nome no Albion)] que estão na guild com outro nome

        run_db: este loop percorre TODOS os membros da guild (99+). Chamada sincrona aqui
        trava o event loop por ~1 round-trip de banco por membro — vários segundos de bot
        mudo por ciclo. Mesma familia do congelamento de 15-20s do requests.get."""
        gente, ausentes, sem_conferir, divergentes = [], [], [], []
        for member in guild.members:
            if member.bot or membro_role not in member.roles:
                continue
            candidatos, confiavel = self._extract_albion_nick(member)
            if not candidatos:
                continue
            # O registro também vale: quem está registrado e na guild fica, com qualquer apelido.
            dele = vinculos.get(str(member.id))
            if dele and dele not in candidatos:
                candidatos.append(dele)

            gente.append((member.id, candidatos, confiavel))
            situacao, parecido = _situacao(candidatos, confiavel, nomes_albion)
            # Quem apareceu, apareceu, mesmo que a lista esteja pela metade.
            if situacao in ('na guild', 'parecido'):
                await database.run_db(database.purge_strike_clear, str(member.id))
            if situacao == 'parecido':
                divergentes.append((member, candidatos[0], parecido))
            elif situacao == 'sem conferir':
                sem_conferir.append((member, candidatos[0]))
            elif situacao == 'ausente':
                ausentes.append(member)
        return gente, ausentes, sem_conferir, divergentes

    async def _tirar_quem_reapareceu(self, guild, ausentes, cands_de, confirmacao):
        """Os ausentes que também não estão na 2a busca. Quem reapareceu fica com a falta zerada.

        Quem reapareceu NÃO sai da fila em silêncio: é sinal de que a primeira resposta veio
        incompleta, e isso precisa ficar registrado pra a gente saber com que frequência
        acontece. Confere TODOS os candidatos, como a 1a passada. Antes só o primeiro (o
        apelido inteiro, ex. "Fulano 🏹"), que nunca casa com a API — quem reaparecia era
        rebaixado mesmo assim (B-07)."""
        reapareceram = [m for m in ausentes
                        if any(c.lower() in (confirmacao or {}) for c in cands_de[m.id])]
        if not reapareceram:
            return ausentes
        for m in reapareceram:
            print(f'[auto_purge] {cands_de[m.id][0]} REAPARECEU na confirmacao — a 1a '
                  f'busca veio incompleta. Nao rebaixado, strike zerado.')
            await database.run_db(database.purge_strike_clear, str(m.id))
        nomes = ', '.join(cands_de[m.id][0] for m in reapareceram[:15])
        if len(reapareceram) > 15:
            nomes += f' e mais {len(reapareceram) - 15}'
        await log_channel(guild, f'ℹ️ **Auto-Purge:** {len(reapareceram)} pessoa(s) '
                                 f'reapareceram na confirmação e NÃO foram rebaixadas '
                                 f'({nomes}). A primeira consulta à API veio incompleta.')
        return [m for m in ausentes if m not in reapareceram]

    async def _quem_sai(self, nomes_albion, gente, ausentes, cands_de, oficial):
        """Conta a falta de cada ausente e decide: ([membros], '') ou ([], motivo de não decidir).

        Só vale se a lista veio inteira, seja 1 pessoa ou 90 (ver _lista_completa). Falta em
        lista pela metade nem é contada."""
        faltas = {}
        if _lista_completa(len(nomes_albion), oficial):
            # Uma falta só não rebaixa (STRIKES_TO_PURGE): a API às vezes deixa
            # 1 nome de fora, e isso nenhuma conferência de tamanho pega.
            for member in ausentes:
                nome = cands_de[member.id][0]
                n = await database.run_db(database.purge_strike_add, str(member.id), nome)
                faltas[member.id] = n
                if n < STRIKES_TO_PURGE:
                    print(f'[auto_purge] {nome}: ausente na API '
                          f'({n}/{STRIKES_TO_PURGE}) — aguardando o proximo ciclo')
        ids, motivo = decidir_purge(nomes_albion, gente, faltas, oficial)
        return [m for m in ausentes if m.id in ids], motivo

    async def _canal_do_recrutamento(self, guild):
        """O canal escolhido em /configurar_canal (Recrutamento) ou, sem ele, o de logs."""
        for chave in ('channel_recrutamento', 'channel_logs'):
            ch_id = await database.run_db(database.get_config, chave)
            canal = guild.get_channel(int(ch_id)) if ch_id else None
            if canal:
                return canal
        return None

    async def _ultimo_resumo(self):
        """(dia, {casos}) do último resumo. Erro de banco propaga: sem saber, mandaria tudo de novo."""
        guardado = await database.run_db(database.get_config, FALTA_LIGAR, True)
        try:
            ultimo = json.loads(guardado or '{}')
            return ultimo.get('dia', ''), set(ultimo.get('quem', ()))
        except (ValueError, AttributeError, TypeError):
            return '', set()

    async def _avisar_quem_falta(self, guild, guild_id, nomes_albion, oficial, secoes):
        """Um resumo para o recrutador: no máximo um por dia, e só quando aparece alguém novo.

        Antes o canal de logs recebia o mesmo aviso de apelido a cada 6 horas: 37 em uma
        semana, sobre 2 pessoas (V3-16). Aviso que se repete ninguém lê."""
        agora = {chave for _, _, casos, _ in secoes for chave, _ in casos}
        dia, quem = await self._ultimo_resumo()
        if agora == quem:
            return
        canal = await self._canal_do_recrutamento(guild)
        if canal is None:
            return
        # Com a lista pela metade, quem faltasse nela pareceria ter saído da guild.
        if oficial is None:
            oficial = await asyncio.get_event_loop().run_in_executor(None, self._get_contagem_oficial, guild_id)
        if not _lista_completa(len(nomes_albion), oficial):
            return
        antes = quem & agora        # quem foi resolvido e voltar a faltar conta como novo
        if agora != antes and dia != _hoje():
            texto, mostrados = _texto_do_resumo(secoes, antes)
            embed = discord.Embed(title='🔗 Quem falta ligar', description=texto, color=cores.OURO)
            embed.set_footer(text='No máximo um aviso por dia, e só quando aparece alguém novo.')
            await canal.send(embed=embed, allowed_mentions=SEM_MENCOES)
            dia, antes = _hoje(), antes | mostrados
        if antes != quem:
            await database.run_db(database.set_config, FALTA_LIGAR,
                                  json.dumps({'dia': dia, 'quem': sorted(antes)}, ensure_ascii=False))

    async def _confirmacao_vale(self, guild, quantos, confirmacao, oficial):
        """A 2a busca veio inteira? A decisão é irreversível pra quem está do outro lado: perde
        cargo e nick. Com a confirmação sem resposta, ou pela metade, ela não confirma nada."""
        if (confirmacao is not None and len(confirmacao) >= MIN_MEMBERS_SANITY
                and _lista_completa(len(confirmacao), oficial)):
            return True
        motivo = ('a API não respondeu' if confirmacao is None
                  else f'a API devolveu só {len(confirmacao)} de {oficial} membros')
        print(f'[auto_purge] ABORTADO na confirmacao: {motivo}. '
              f'Nenhum cargo alterado — os strikes ficam e o proximo '
              f'ciclo tenta de novo.')
        await log_channel(guild, f'⚠️ **Auto-Purge não rebaixou ninguém:** ia rebaixar '
                                 f'**{quantos}** pessoa(s), mas na hora de confirmar '
                                 f'{motivo}. Nada foi alterado e não precisa fazer nada: o próximo ciclo '
                                 'confere de novo.')
        return False

    async def _rebaixar(self, member, candidatos, membro_role, amigo_role):
        """Saiu da guild: adiciona Amigo, remove Membro, troca [NM] por [AMG]. Devolve '' ou o que deu errado.

        O Amigo entra antes de o Membro sair. Na ordem contrária, uma falha no meio deixava a
        pessoa sem cargo nenhum, e a volta seguinte não consertava: só quem tem Membro é
        conferido (V3-15)."""
        try:
            await member.add_roles(amigo_role, reason='Auto-purge: saiu da guild no Albion')
            await member.remove_roles(membro_role, reason='Auto-purge: saiu da guild no Albion')
        except discord.Forbidden:
            print(f'[auto_purge] Sem permissao para alterar {member.display_name}')
            return 'o Discord não deixou. O cargo do bot precisa ficar acima dos cargos Membro e Amigo'
        except Exception as e:
            print(f'[auto_purge] Erro ao alterar {member.display_name}: {e}', file=sys.stderr)
            return 'o Discord deu erro'
        # As faltas acabam aqui: sem isto, quem voltasse para a guild já começava com duas
        # e caía na primeira lista incompleta (V3-14).
        await database.run_db(database.purge_strike_clear, str(member.id))
        # O nome limpo (só letras/números, como no Albion) em vez do
        # apelido cru: "[AMG] Fulano 🏹" levava o emoji junto.
        limpo = next((c for c in reversed(candidatos) if re.fullmatch(r'[A-Za-z0-9_]+', c)), candidatos[0])
        # Forbidden: dono do servidor ou cargo acima do bot. Os cargos já foram trocados.
        with sem_derrubar(f'auto_purge: apelido de {candidatos[0]}', discord.Forbidden):
            await member.edit(nick=('[AMG] ' + limpo)[:32], reason='Auto-purge: saiu da guild')
        print(f'[auto_purge] {candidatos[0]} -> Membro removido, Amigo adicionado, nick [AMG]')
        return ''

    async def _anunciar_saidas(self, guild, mudaram):
        """Posta quem perdeu o cargo: [(membro, nome no Albion)]."""
        ch_id = (await database.run_db(database.get_config, 'channel_saidas_membros')
                 or await database.run_db(database.get_config, 'channel_logs'))
        channel = guild.get_channel(int(ch_id)) if ch_id else None
        if not channel:
            return
        embed = discord.Embed(
            title='Auto-Purge — Cargos atualizados',
            description=f'**{len(mudaram)}** membro(s) saíram da guild no Albion Online.\n**Membro** removido, **Amigo** adicionado, nick **[NM] → [AMG]**.',
            color=cores.OURO
        )
        for m, nome in mudaram[:15]:
            embed.add_field(name=nome, value=f'{m.mention}\n[NM] → [AMG]', inline=True)
        if len(mudaram) > 15:
            embed.add_field(name='...', value=f'E mais {len(mudaram) - 15}', inline=False)
        embed.set_footer(text='XnoMercy Auto-Purge | Verificação a cada 6h')
        await channel.send(embed=embed)

    @purge_check_task.before_loop
    async def before_purge(self):
        await self.bot.wait_until_ready()

    @discord.app_commands.command(
        name='quem_e',
        description='[LÍDER] Descobre quem é um Discord ID solto (nome, saldo, histórico).')
    @discord.app_commands.describe(discord_id='O ID numérico (18-19 dígitos)')
    async def quem_e(self, interaction: discord.Interaction, discord_id: str):
        """Um id aparece sozinho em auditoria e não há de onde tirar o nome: quem
        saiu do Discord some da API, e o snowflake só entrega a data de criação da
        conta. Mas o nome ficou GRAVADO nas nossas tabelas na hora em que a ação
        aconteceu — este comando varre todas.
        """
        import permissions
        if not permissions.is_financial(interaction.user):
            await interaction.response.send_message(
                permissions.SO_LIDERANCA, ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)

        did = ''.join(ch for ch in discord_id if ch.isdigit())
        if not (17 <= len(did) <= 20):
            await interaction.followup.send(
                f'❌ `{discord_id}` não parece um Discord ID (são 17 a 20 números). Confira e tente de novo.',
                ephemeral=True)
            return

        n = chr(10)
        partes = [f'**ID `{did}`**']

        # Data de criação: sai do próprio número, sem consultar nada. É o único
        # dado que existe mesmo quando a conta sumiu de tudo.
        try:
            from datetime import datetime, timezone
            criado = datetime.fromtimestamp(((int(did) >> 22) + 1420070400000) / 1000,
                                            tz=timezone.utc)
            partes.append(f'Conta criada em **{criado:%d/%m/%Y}** '
                          f'(vem do próprio ID, não do banco).')
        except Exception:
            pass   # número comprido demais para ser um ID: a resposta sai sem a data

        # No servidor agora?
        membro = interaction.guild.get_member(int(did))
        if membro:
            partes.append(f'Está no servidor: {membro.mention} — '
                          f'apelido **{membro.display_name}**')
        else:
            partes.append('_Não está no servidor hoje._')

        dados = await database.run_db(database.rastrear_discord_id, did)
        if dados is None:
            await interaction.followup.send(
                f'{n.join(partes)}{n}{n}❌ Não consegui ler o banco agora. Tente de novo em alguns minutos.',
                ephemeral=True)
            return

        if dados['nomes']:
            partes.append(f'{n}**Nome(s) gravado(s) no nosso banco:** '
                          + ', '.join(f'`{x}`' for x in dados['nomes']))
        if dados['fontes']:
            partes.append(f'{n}**Onde aparece:**')
            for tabela, linhas in dados['fontes'].items():
                resumo = '; '.join(str(tuple(r)) for r in linhas[:3])
                partes.append(f'• `{tabela}` — {resumo[:160]}')
        else:
            # Distinguir "não achei" de "não olhei" é o ponto: se o banco não tem
            # nada, essa pessoa nunca interagiu com o bot, e isso é uma resposta.
            partes.append(f'{n}Nenhum registro no banco. Esse ID nunca movimentou '
                          f'prata, entrou em evento nem abriu ticket aqui.')

        from discord_utils import cortar, enviar_embed, LIM_DESCRICAO
        embed = discord.Embed(title='Rastreando Discord ID',
                              description=cortar(n.join(partes), LIM_DESCRICAO),
                              color=cores.OURO)
        await enviar_embed(interaction.followup, embed, rotulo='quem_e', ephemeral=True)

    @discord.app_commands.command(
        name='conferir_amigos',
        description='[LÍDER] Quem está como Amigo mas VOLTOU pra guild no Albion.')
    async def conferir_amigos(self, interaction: discord.Interaction):
        """Responde a pergunta "tem alguem como Amigo que eu preciso corrigir?".

        O auto-purge so olha quem tem [NM]: quem ja foi rebaixado pra Amigo sai
        do radar dele pra sempre. Entao quem foi rebaixado por engano — ou quem
        saiu e VOLTOU pra guild depois — fica preso como Amigo sem nada avisar.

        Este comando olha o outro lado: pega todo mundo com o cargo Amigo e
        confere contra a lista da guild no Albion.
        """
        import permissions
        if not permissions.is_financial(interaction.user):
            await interaction.response.send_message(
                permissions.SO_LIDERANCA, ephemeral=True)
            return

        # A rota de membros leva 31-34s. Deferir da 15 minutos; sem isso o
        # Discord desiste em 3.
        await interaction.response.defer(ephemeral=True)

        loop = asyncio.get_event_loop()
        guild_id = await loop.run_in_executor(None, self._get_albion_guild_id)
        if not guild_id:
            await interaction.followup.send(
                '❌ Não achei a guild no Albion agora (a API pode estar fora). Tente daqui a pouco.',
                ephemeral=True)
            return
        nomes_albion = await loop.run_in_executor(
            None, self._get_guild_members_albion, guild_id)
        if nomes_albion is None or len(nomes_albion) < MIN_MEMBERS_SANITY:
            # Mesma regra do ciclo automático: sem lista confiável não se afirma
            # nada. Dizer "ninguém precisa voltar" com a API fora seria pior que
            # não responder — é a resposta que a pessoa quer ouvir, e errada.
            await interaction.followup.send(
                '❌ A API do Albion não respondeu (ou devolveu lista curta demais). '
                'Não dá pra afirmar nada sobre quem voltou — tente daqui a pouco.',
                ephemeral=True)
            return

        guild = interaction.guild
        amigo_role = discord.utils.get(guild.roles, name=ROLE_AMIGO)
        if not amigo_role:
            await interaction.followup.send(
                f'❌ Não achei o cargo **{ROLE_AMIGO}** neste servidor. Crie um cargo com esse nome '
                'exato e tente de novo.', ephemeral=True)
            return

        vinculos = await database.run_db(database.personagens_vinculados)
        exatos, a_confirmar, parecidos, fora, sem_tag = [], [], [], [], []
        for m in amigo_role.members:
            if m.bot:
                continue
            # O botão devolve o cargo Membro: só vale para quem o registro diz que é
            # esse personagem. O apelido, qualquer um troca (SEG-12).
            dele = vinculos.get(str(m.id), '').lower()
            if dele in nomes_albion:
                exatos.append((m, nomes_albion[dele]))
                continue
            candidatos, _ = self._extract_albion_nick(m, prefixo='[AMG]')
            if not candidatos:
                sem_tag.append(m)
                continue
            achou = next((c for c in candidatos if c.lower() in nomes_albion), None)
            if achou:
                a_confirmar.append((m, nomes_albion[achou.lower()]))
                continue
            perto = _parecido_na_guild(candidatos, nomes_albion, nomes_albion)
            if perto:
                parecidos.append((m, candidatos[0], perto))
            else:
                fora.append(m)

        n = chr(10)
        partes = [f'**{len(amigo_role.members)}** com o cargo {ROLE_AMIGO}, '
                  f'conferidos contra **{len(nomes_albion)}** membros da guild.']

        if exatos:
            partes.append(
                f'{n}✅ **{len(exatos)} VOLTOU pra guild — devolva Membro e [NM]:**{n}'
                + n.join(f'• {m.mention} — `{nome}`' for m, nome in exatos[:20]))
        if a_confirmar:
            partes.append(
                f'{n}🔎 **{len(a_confirmar)} com o nome de alguém da guild, mas sem vínculo no '
                f'registro — confira se é a mesma pessoa e use `/registrar`:**{n}'
                + n.join(f'• {m.mention} — `{nome}`' for m, nome in a_confirmar[:20]))
        if parecidos:
            # Separado dos exatos de propósito: aqui o apelido NÃO bate, então
            # além do cargo é o nick que precisa de conserto — e é justamente
            # esse caso que fazia a pessoa ser rebaixada de novo no ciclo seguinte.
            partes.append(
                f'{n}⚠️ **{len(parecidos)} na guild com apelido DIFERENTE — '
                f'corrija o nick também:**{n}'
                + n.join(f'• {m.mention} — apelido diz `{esc}`, na guild é `{real}`'
                         for m, esc, real in parecidos[:20]))
        if sem_tag:
            partes.append(
                f'{n}❔ **{len(sem_tag)} sem `[AMG]` no apelido — não deu pra conferir. '
                f'Ponha `[AMG] NomeDaConta` e rode de novo:**{n}'
                + n.join(f'• {m.mention}' for m in sem_tag[:10]))
        if not exatos and not a_confirmar and not parecidos:
            partes.append(f'{n}Ninguém pra corrigir: os {len(fora)} conferíveis '
                          f'realmente não estão na guild.')
        else:
            partes.append(f'{n}_Os outros {len(fora)} realmente não estão na guild._')

        from discord_utils import cortar, LIM_DESCRICAO
        embed = discord.Embed(
            title='Amigos que voltaram pra guild',
            description=cortar(n.join(partes), LIM_DESCRICAO),
            color=cores.OURO)
        from discord_utils import enviar_embed
        # Botão "corrigir" só pros que o registro diz quem são. Os outros continuam
        # à mão: adivinhar pelo apelido pode virar outra pessoa.
        view = None
        membro_role = discord.utils.get(guild.roles, name=ROLE_MEMBRO)
        if exatos and membro_role:
            view = CorrigirAmigosView(exatos, interaction.user.id, membro_role, amigo_role)
        await enviar_embed(interaction.followup, embed,
                           rotulo='conferir_amigos', ephemeral=True,
                           **({'view': view} if view else {}))


class CorrigirAmigosView(discord.ui.View):
    """Devolve Membro e [NM] a quem está como Amigo mas está na guild.

    Em 07/10 isso foi feito à mão em 16 pessoas depois de uma limpeza grande.
    Só quem rodou o comando aperta; cada um é conferido de novo na hora (pode
    ter mudado entre a lista e o clique)."""

    def __init__(self, alvos, autor_id, membro_role, amigo_role):
        super().__init__(timeout=600)
        self.alvos, self.autor_id = alvos, autor_id
        self.membro_role, self.amigo_role = membro_role, amigo_role
        self.corrigir.label = f'Corrigir os {len(alvos)}'

    @discord.ui.button(label='Corrigir', style=discord.ButtonStyle.success)
    async def corrigir(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.autor_id:
            await interaction.response.send_message(
                '❌ Só quem rodou o comando pode corrigir. Rode `/conferir_amigos` você também.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        feitos, erros = [], []
        for m, nome in self.alvos:
            try:
                if self.amigo_role in m.roles:
                    await m.remove_roles(self.amigo_role, reason='Conferir amigos: está na guild no Albion')
                if self.membro_role not in m.roles:
                    await m.add_roles(self.membro_role, reason='Conferir amigos: está na guild no Albion')
                try:
                    await m.edit(nick=('[NM] ' + nome)[:32], reason='Conferir amigos')
                except discord.Forbidden:
                    pass   # dono do servidor / cargo acima do bot: cargo já foi
                feitos.append(nome)
            except Exception as e:
                print(f'[conferir_amigos] não corrigi {nome}: {e!r}', file=sys.stderr)
                erros.append(nome)
        button.disabled = True
        with sem_derrubar('conferir_amigos: desligar o botão'):
            await interaction.edit_original_response(view=self)
        msg = f'✅ Corrigidos: {len(feitos)}' + (
            f' · ❌ falharam: {", ".join(erros)}. Confira se o cargo do bot está acima dos cargos **{ROLE_MEMBRO}** '
            f'e **{ROLE_AMIGO}** e rode `/conferir_amigos` de novo.' if erros else '')
        print(f'[conferir_amigos] {msg} — por {interaction.user}')
        await interaction.followup.send(msg, ephemeral=True)


async def setup(bot):
    await bot.add_cog(AutoPurgeCog(bot))
