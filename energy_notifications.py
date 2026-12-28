"""
Cog de notificações de energia + logs + broadcast.
- check_pending (30s): notificação instantânea de energia para devedores
- check_logs (15s): posta logs pendentes no canal de logs do Discord
- check_broadcast (30s): envia DM em massa para todos, ou só para os cargos
  escolhidos no site; também publica a lista de cargos pro site (10 min)
- weekly_check (1h): cobrança semanal de energia (segunda 12h BRT), com a data da planilha
"""
import asyncio
import contextlib
import json
import re
import sys
import time
import discord
from discord.ext import commands, tasks
import datetime
import config
import database
from energia_membros import membros_guardados, so_membros
from discord_utils import SEM_MENCOES, alertar_financeiro, sem_derrubar

PLANILHA_VALE_DIAS = 7     # planilha de energia mais velha que isto não cobra ninguém (V3-30)


def _palavras(nome):
    """'[Vice. Lider] ⚔️TROVOADA' -> {'trovoada'}: sem tags [..] e sem emoji."""
    return set(re.findall(r'\w+', re.sub(r'\[[^\]]*\]', ' ', (nome or '').lower())))


@contextlib.contextmanager
def _db():
    """Conexão do pool compartilhado (database.get_connection), devolvida SEMPRE.

    Até 24/09 este módulo abria uma conexão pg8000 PRÓPRIA a cada ciclo — com
    handshake TLS completo — nas quatro rotinas de 15 e 30 segundos: umas 8
    conexões novas por minuto, 11 mil por dia, e cada uma dentro do loop do
    Discord, travando o bot durante o aperto de mão. Agora pega do pool e todo
    uso passa por database.run_db (fora do loop).
    """
    conn = database.get_connection()
    try:
        yield conn
    finally:
        database.release(conn)


def _ler_site_config(chave):
    with _db() as conn:
        c = conn.cursor()
        c.execute('SELECT value FROM site_config WHERE key=%s', (chave,))
        r = c.fetchone()
    return r[0] if r else None


def _limpar_site_config(chave):
    with _db() as conn:
        c = conn.cursor()
        c.execute("UPDATE site_config SET value='' WHERE key=%s", (chave,))
        conn.commit()


def _tirar_broadcast():
    """(mensagem, cargos) da fila, já limpos, numa transação só. None se não há mensagem.

    Eram idas separadas ao banco: um envio que chegasse entre as duas limpezas perdia os
    cargos e a mensagem saía para TODOS (revisão de 30/10, M-1). O FOR UPDATE faz o
    add_broadcast do site esperar. Cargos ilegíveis levantam com a mensagem na fila."""
    with _db() as conn:
        c = conn.cursor()
        try:
            c.execute("SELECT key, value FROM site_config WHERE key IN "
                      "('broadcast_pending', 'broadcast_cargos') FOR UPDATE")
            lido = dict(c.fetchall())
            msg = lido.get('broadcast_pending')
            if not msg:
                conn.rollback()
                return None
            cargos = _cargos_do_broadcast(lido.get('broadcast_cargos'))
            c.execute("UPDATE site_config SET value='' WHERE key IN ('broadcast_pending', 'broadcast_cargos')")
            conn.commit()
            return msg, cargos
        except Exception:
            conn.rollback()
            raise


def _gravar_site_config(chave, valor):
    with _db() as conn:
        c = conn.cursor()
        c.execute("""INSERT INTO site_config (key, value) VALUES (%s, %s)
                     ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""", (chave, valor))
        conn.commit()


def _canal_de_logs():
    with _db() as conn:
        c = conn.cursor()
        c.execute("SELECT value FROM guild_config WHERE key='channel_logs'")
        r = c.fetchone()
    return r[0] if r and r[0] else ''


def _logs_pendentes(limite=5):
    """([(id, texto)], canal de logs): os próximos avisos do site, sem tirar da fila."""
    with _db() as conn:
        c = conn.cursor()
        c.execute('SELECT id, message FROM pending_logs ORDER BY id LIMIT %s', (limite,))
        rows = c.fetchall()
    return rows, (_canal_de_logs() if rows else '')


def _apagar_log(id_):
    with _db() as conn:
        conn.cursor().execute('DELETE FROM pending_logs WHERE id=%s', (id_,))
        conn.commit()


def _planilha_ate():
    """Até quando vai a última planilha de energia (UTC, como as datas do jogo), ou None.

    Quitação marcada na mão, no site, também vira lançamento, com a hora do clique: não conta."""
    with _db() as conn:
        c = conn.cursor()
        c.execute("SELECT MAX(recorded_at) FROM energy_records WHERE COALESCE(reason, '') NOT LIKE %s "
                  "AND COALESCE(reason, '') NOT LIKE %s", ('Quitado na mão por %', 'Depositou a energia de %'))
        return c.fetchone()[0]


def _dia_e_hora(quando):
    """'27/12 às 18h30', em Brasília, de uma data UTC sem fuso."""
    return (quando - datetime.timedelta(hours=3)).strftime('%d/%m às %Hh%M') if quando else 'a última planilha'


def _lista_de_cargos(guild):
    """[{'nome', 'membros'}] do cargo mais alto pro mais baixo, pra a tela de
    broadcast do site. Sem o @everyone e sem os cargos de bot (managed)."""
    cargos = sorted((r for r in guild.roles if not r.is_default() and not r.managed),
                    key=lambda r: r.position, reverse=True)
    return [{'nome': r.name, 'membros': sum(1 for m in r.members if not m.bot)} for r in cargos]


def _cargos_do_broadcast(texto):
    """Os cargos que o site gravou junto da mensagem; [] (todo mundo) se vazio.
    JSON estragado NÃO vira "todo mundo": levanta, e a mensagem fica parada."""
    if not texto:
        return []
    lista = json.loads(texto)
    return [str(c) for c in lista if str(c).strip()]


def _destinatarios(membros, cargos):
    """Quem recebe: sem cargo, todo mundo (menos bots); com cargo, quem tem PELO
    MENOS UM deles. Pelo nome, igual o site mostra."""
    if not cargos:
        return [m for m in membros if not m.bot]
    alvo = set(cargos)
    return [m for m in membros if not m.bot and any(r.name in alvo for r in m.roles)]


EXCLUDE = ['gayzaoviadao']

class EnergyNotifications(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.check_pending.start()
        self.weekly_check.start()
        self.check_logs.start()
        self.check_broadcast.start()

    def cog_unload(self):
        self.check_pending.cancel()
        self.weekly_check.cancel()
        self.check_logs.cancel()
        self.check_broadcast.cancel()

    _alerted_errors = set()  # nível de classe: um aviso por tipo de erro, não por instância
    _consecutive_failures = {}  # key -> contagem de falhas seguidas
    _backoff_until = {}         # key -> datetime até quando pular a tentativa

    def _get_guild(self):
        return config.get_home_guild(self.bot)

    _cargos_publicados_em = 0.0   # time.time() da última publicação (ver _publicar_cargos)

    async def _publicar_cargos(self, intervalo=600):
        """Grava em site_config a lista de cargos, pra o site montar a escolha do
        broadcast. A cada 10 min, e só se mudou. Falhar aqui não segura o broadcast."""
        if time.time() - self._cargos_publicados_em < intervalo:
            return
        self._cargos_publicados_em = time.time()
        try:
            guild = self._get_guild()
            if not guild:
                return
            novo = json.dumps(_lista_de_cargos(guild), ensure_ascii=False)
            if novo != await database.run_db(_ler_site_config, 'discord_cargos'):
                await database.run_db(_gravar_site_config, 'discord_cargos', novo)
        except Exception as e:
            print(f'[broadcast] nao publiquei os cargos: {e!r}', file=sys.stderr)

    async def _aviso_broadcast(self, guild, texto):
        try:
            ch = await database.run_db(_canal_de_logs)
            channel = guild.get_channel(int(ch)) if ch else None
            if channel:
                await channel.send(texto, allowed_mentions=SEM_MENCOES)
        except Exception as e:
            print(f'[broadcast] aviso no canal de logs: {e!r}', file=sys.stderr)

    def _in_backoff(self, key):
        """True se essa rotina falhou repetidamente e ainda está no período de
        espera — sem isso, uma queda persistente do Postgres fazia o bot tentar
        reconectar do zero a cada 15-30s pra sempre, sem nenhum recuo."""
        until = self._backoff_until.get(key)
        return until is not None and datetime.datetime.utcnow() < until

    def _record_failure(self, key):
        n = self._consecutive_failures.get(key, 0) + 1
        self._consecutive_failures[key] = n
        if n >= 3:
            cooldown = min(600, 30 * (2 ** (n - 3)))  # exponencial, teto de 10min
            self._backoff_until[key] = datetime.datetime.utcnow() + datetime.timedelta(seconds=cooldown)

    def _record_success(self, key):
        self._consecutive_failures.pop(key, None)
        self._backoff_until.pop(key, None)
        # Recuperou: se quebrar DE NOVO, avisa de novo. Antes o aviso era um
        # só por processo — a segunda queda (dias depois) passava calada.
        self._alerted_errors.discard(key)

    async def _alert_once(self, key, detail):
        """Manda UM aviso pro canal de logs quando check_pending/check_logs/
        check_broadcast/weekly_check falham — essas rotinas dependem de tabelas
        (energy_records/site_config/pending_logs) que pertencem ao site, não a
        este bot. Se o schema lá mudar ou o site nunca tiver rodado, a rotina
        morria silenciosamente pra sempre (só um print perdido nos logs do
        Railway). Um aviso só (não a cada 15-30s) já dá visibilidade suficiente
        sem virar spam."""
        if key in self._alerted_errors:
            return
        self._alerted_errors.add(key)
        with sem_derrubar('energia: aviso no canal de logs'):
            guild = self._get_guild()
            if not guild:
                return
            ch_id = await database.run_db(database.get_config, 'channel_logs')
            if not ch_id:
                return
            ch = guild.get_channel(int(ch_id))
            if ch:
                await ch.send(
                    f'⚠️ **[energy_notifications]** `{key}` falhando: {detail}\n'
                    f'Verifique se as tabelas do site (energy_records/site_config/pending_logs) existem.',
                    allowed_mentions=SEM_MENCOES
                )

    def _find_member(self, guild, player_name):
        """Membro do Discord pelo nome Albion — PALAVRA INTEIRA do nick.

        Antes casava por trecho (`nome in nick`): o devedor "Rafa", já fora do
        servidor, casava com "[NM] Rafael", e a cobrança de energia ia pra outra
        pessoa. Os nicks vêm decorados ("[Vice. Lider] ⚔️TROVOADA",
        "[NM] Tmpasta  🐒") — por isso compara palavra a palavra, sem as tags
        entre colchetes e sem emoji. Com mais de um candidato (conta principal e
        alternativa), prefere quem tem nick no servidor.
        """
        alvo = (player_name or '').strip().lower()
        if not alvo:
            return None
        achados = [m for m in guild.members
                   if alvo == (m.name or '').lower()
                   or alvo in _palavras(m.nick) or alvo in _palavras(m.display_name)]
        achados.sort(key=lambda m: not m.nick)
        return achados[0] if achados else None

    def _get_debtors(self):
        """Busca devedores do banco (exclui players da lista). Roda via run_db.

        Erro de banco SOBE. Antes devolvia [] — igual a "ninguém devendo" — e a
        notificação pendente, que já tinha sido apagada da fila, sumia sem
        aviso nenhum.

        "Beltrano" e "beltrano" são a mesma pessoa (BUG-D3): junta por
        LOWER(player) e mostra a grafia mais frequente, que é a do jogo. É a
        mesma conta do site (db.py, _ENERGIA_NOME).
        """
        with _db() as conn:
            c = conn.cursor()
            exclude_lower = [e.lower() for e in EXCLUDE]
            if exclude_lower:
                placeholders = ','.join(['%s'] * len(exclude_lower))
                c.execute(f'''
                    SELECT mode() WITHIN GROUP (ORDER BY player), SUM(amount) as balance
                    FROM energy_records
                    WHERE LOWER(player) NOT IN ({placeholders})
                    GROUP BY LOWER(player)
                    HAVING SUM(amount) < 0
                    ORDER BY SUM(amount) ASC
                ''', exclude_lower)
            else:
                c.execute('''
                    SELECT mode() WITHIN GROUP (ORDER BY player), SUM(amount) as balance
                    FROM energy_records
                    GROUP BY LOWER(player)
                    HAVING SUM(amount) < 0
                    ORDER BY SUM(amount) ASC
                ''')
            rows = c.fetchall()
            # Quem saiu da guild NÃO é cobrado (19/10/2026): a energia dele fica no
            # banco e aparece no site em "fora da guild", só pra gestão saber.
            rows = so_membros(rows, membros_guardados(c, conn))
        return [{'player': r[0], 'debt': abs(r[1])} for r in rows]

    async def _send_notifications(self, message_template, debtors=None, semana=''):
        """Envia DM para cada devedor com a mensagem customizada.

        debtors: lista já lida (check_pending lê ANTES de apagar a pendente).
        Sem ela, lê aqui — e erro de banco sobe pra rotina que chamou.
        semana: a da cobrança semanal; quem já recebeu a dela não recebe de novo."""
        guild = self._get_guild()
        if not guild:
            print('[energy] Guild não encontrada')
            return 0

        if debtors is None:
            debtors = await database.run_db(self._get_debtors)
        if not debtors:
            print('[energy] Nenhum devedor')
            return 0

        ate = _dia_e_hora(await database.run_db(_planilha_ate)) if '{ate}' in message_template else ''
        ja = await self._ja_cobrados(semana) if semana else set()
        sent = 0
        for d in debtors:
            if d['player'].lower() in ja:
                continue
            member = self._find_member(guild, d['player'])
            if not member:
                print(f'[energy] Membro não encontrado: {d["player"]}')
                continue
            if member.bot:
                continue

            if semana:
                # Anota ANTES de mandar: se o bot cair bem aqui, uma pessoa fica sem a DM
                # nesta semana. Na ordem contrária, ela receberia duas.
                ja.add(d['player'].lower())
                await database.run_db(_gravar_site_config, 'energy_weekly_enviados',
                                      json.dumps({'semana': semana, 'quem': sorted(ja)}, ensure_ascii=False))
            msg = (message_template.replace('{player}', d['player']).replace('{divida}', str(d['debt']))
                   .replace('{ate}', ate))
            try:
                await member.send(msg, allowed_mentions=SEM_MENCOES)
                sent += 1
                print(f'[energy] DM enviada: {d["player"]} (dívida: {d["debt"]})')
            except discord.Forbidden:
                print(f'[energy] DM bloqueada: {d["player"]}')
            except Exception as e:
                print(f'[energy] Erro DM {d["player"]}: {e}', file=sys.stderr)

        return sent

    # ── Notificação instantânea de energia (30s) ──────────────────────────────
    @tasks.loop(seconds=30)
    async def check_pending(self):
        """Verifica se tem notificação instantânea pendente."""
        if self._in_backoff('check_pending'):
            return
        try:
            msg = await database.run_db(_ler_site_config, 'energy_pending_msg')

            if msg:
                print(f'[energy] Notificação pendente encontrada: {msg[:50]}...')
                # Devedores ANTES de limpar a pendente: se o banco falhar aqui,
                # a mensagem fica na fila e sai no próximo ciclo, em vez de
                # sumir (a ordem antiga apagava primeiro).
                devedores = await database.run_db(self._get_debtors)
                await database.run_db(_limpar_site_config, 'energy_pending_msg')
                sent = await self._send_notifications(msg, devedores)
                print(f'[energy] Notificação enviada para {sent} devedores')
            self._record_success('check_pending')
        except Exception as e:
            print(f'[energy] Erro check_pending: {e}', file=sys.stderr)
            self._record_failure('check_pending')
            await self._alert_once('check_pending', str(e))

    @check_pending.before_loop
    async def before_check_pending(self):
        await self.bot.wait_until_ready()

    # ── Logs pendentes → canal do Discord (15s) ──────────────────────────────
    @tasks.loop(seconds=15)
    async def check_logs(self):
        """Posta no canal de logs os avisos que o site deixou na fila.

        Só sai da fila o que foi postado (V3-31): a linha era apagada antes, e com o Discord
        fora na hora o aviso sumia."""
        if self._in_backoff('check_logs'):
            return
        try:
            rows, log_channel_id = await database.run_db(_logs_pendentes)
            guild = self._get_guild() if rows and log_channel_id else None
            channel = guild.get_channel(int(log_channel_id)) if guild else None
            if channel:
                for id_, texto in rows:
                    # Postado, mas o banco falhou ao apagar: não posta de novo.
                    if id_ > self._ultimo_log:
                        await self._postar_log(channel, texto)
                        self._ultimo_log = id_
                    await database.run_db(_apagar_log, id_)
            self._record_success('check_logs')
        except Exception as e:
            print(f'[logs] Erro check_logs: {e}', file=sys.stderr)
            self._record_failure('check_logs')
            await self._alert_once('check_logs', str(e))

    _ultimo_log = 0      # id do último aviso postado por este processo

    async def _postar_log(self, channel, texto):
        try:
            await channel.send(texto, allowed_mentions=SEM_MENCOES)
            print(f'[logs] Log postado: {texto[:50]}...')
        except discord.HTTPException as e:
            if e.status != 400:
                raise
            # O Discord não aceita este texto: insistir trancaria os seguintes.
            print(f'[logs] aviso recusado pelo Discord ({e!r}): {texto[:200]}', file=sys.stderr)

    @check_logs.before_loop
    async def before_check_logs(self):
        await self.bot.wait_until_ready()

    # ── Broadcast: DM em massa para TODOS (30s) ──────────────────────────────
    @tasks.loop(seconds=30)
    async def check_broadcast(self):
        """Verifica se tem mensagem broadcast pendente e envia DM para TODOS."""
        if self._in_backoff('check_broadcast'):
            return
        try:
            await self._publicar_cargos()
            # Sai da fila ANTES de enviar: broadcast é pra TODOS, e mandar
            # duas vezes (se o ciclo seguinte pegasse a mesma) é pior que falhar.
            pendente = await database.run_db(_tirar_broadcast)
            self._record_success('check_broadcast')

            if not pendente:
                return

            msg, cargos = pendente
            print(f'[broadcast] Mensagem pendente encontrada: {msg[:50]}...')

            guild = self._get_guild()
            if not guild:
                print('[broadcast] Guild não encontrada')
                return

            # Aviso de INÍCIO, com previsão: são ~2s por DM (a pausa abaixo + a
            # ida ao Discord), e com ~750 pessoas o envio leva quase meia hora.
            # Em 07/10 a liderança viu 38 nomes no log e achou que tinha travado
            # — estava no meio. E reiniciar o bot nesse meio-tempo corta o envio
            # (a pendente já foi limpa), então o aviso diz isso também.
            destinatarios = _destinatarios(guild.members, cargos)
            publico = ('cargo ' + ', '.join(cargos)) if cargos else 'todos'
            if cargos and not destinatarios:
                await self._aviso_broadcast(guild, f'📣 **Broadcast não enviado:** ninguém tem o cargo '
                                                   f'{", ".join(cargos)}. Mensagem: {msg[:200]}')
                return
            minutos = max(1, round(len(destinatarios) * 2.3 / 60))
            try:
                ch = await database.run_db(_canal_de_logs)
                channel = guild.get_channel(int(ch)) if ch else None
                if channel:
                    await channel.send(
                        f'📣 **Broadcast começou** ({publico}): {len(destinatarios)} pessoas, uma DM a cada '
                        f'~2s — termina em uns **{minutos} min** '
                        f'(<t:{int(time.time()) + minutos * 60}:t>). Não reinicie o bot até '
                        f'aparecer o resumo aqui; quem tem DM fechada não recebe.',
                        allowed_mentions=SEM_MENCOES)
            except Exception as e:
                print(f'[broadcast] nao consegui avisar o inicio: {e!r}', file=sys.stderr)
            print(f'[broadcast] enviando para {len(destinatarios)} pessoas (~{minutos} min)')

            sent = 0
            failed = 0
            for member in destinatarios:
                try:
                    await member.send(msg, allowed_mentions=SEM_MENCOES)
                    sent += 1
                    print(f'[broadcast] DM enviada: {member.display_name}')
                except discord.Forbidden:
                    failed += 1
                except Exception as e:
                    failed += 1
                    print(f'[broadcast] Erro DM {member.display_name}: {e}', file=sys.stderr)
                # Pausa entre DMs — sem isso, num servidor grande o loop estourava o
                # rate limit global do Discord e travava os outros comandos do bot
                # enquanto o broadcast rodava.
                await asyncio.sleep(1.5)

            print(f'[broadcast] Concluído: {sent} enviadas, {failed} falharam')

            # Posta resultado no canal de logs
            with sem_derrubar('broadcast: resumo no canal de logs'):
                ch = await database.run_db(_canal_de_logs)
                if ch:
                    channel = guild.get_channel(int(ch))
                    if channel:
                        await channel.send(
                            f'**Broadcast enviado** ({publico})\nMensagem: {msg[:200]}\n'
                            f'Enviadas: {sent} | Falharam: {failed}',
                            allowed_mentions=SEM_MENCOES)

        except Exception as e:
            print(f'[broadcast] Erro check_broadcast: {e}', file=sys.stderr)
            self._record_failure('check_broadcast')
            await self._alert_once('check_broadcast', str(e))

    @check_broadcast.before_loop
    async def before_check_broadcast(self):
        await self.bot.wait_until_ready()

    # ── Cobrança semanal (segunda 12h BRT) ─────────────────────────────────────
    async def _planilha_velha(self, ate, semana):
        """Planilha de mais de 7 dias cobra quem já pagou: espera a nova e avisa a liderança, uma vez."""
        if datetime.datetime.utcnow() - ate <= datetime.timedelta(days=PLANILHA_VALE_DIAS):
            return False
        if await database.run_db(_ler_site_config, 'energy_weekly_parada') != semana:
            await alertar_financeiro(
                self._get_guild(), 'Cobrança de energia esperando a planilha',
                f'A última planilha vai até **{_dia_e_hora(ate)}**. Envie a nova pelo site (Energia) ou pelo app, '
                'e a cobrança desta semana sai sozinha em até 1 hora. Se não quiser cobrar nesta semana, '
                'não precisa fazer nada.')
            await database.run_db(_gravar_site_config, 'energy_weekly_parada', semana)
        return True

    async def _ja_cobrados(self, semana):
        """Quem já recebeu a cobrança desta semana, em minúsculas."""
        try:
            d = json.loads(await database.run_db(_ler_site_config, 'energy_weekly_enviados') or '{}')
        except ValueError:
            return set()
        return set(d.get('quem') or []) if d.get('semana') == semana else set()

    @tasks.loop(hours=1)
    async def weekly_check(self):
        """Toda segunda-feira 12h BRT envia cobrança semanal.

        Antes checava só `weekday()==0 and hour==12` — reinício do bot bem
        nessa janela pulava a cobrança da semana inteira sem recuperação. Agora
        dispara assim que "now" passar do alvo (segunda 12h desta semana) e
        marca via site_config pra não duplicar — cobre atraso de horas/dias."""
        if self._in_backoff('weekly_check'):
            return
        try:
            now = datetime.datetime.utcnow() - datetime.timedelta(hours=3)  # BRT
            week_monday = now - datetime.timedelta(days=now.weekday())
            target = week_monday.replace(hour=12, minute=0, second=0, microsecond=0)
            if now < target:
                return
            week_key = target.strftime('%Y-%m-%d')

            ligado = await database.run_db(_ler_site_config, 'energy_weekly_enabled')
            last_sent = await database.run_db(_ler_site_config, 'energy_weekly_last_sent')
            self._record_success('weekly_check')

            if ligado != '1':
                return
            if last_sent == week_key:
                return  # já enviado essa semana

            ate = await database.run_db(_planilha_ate)
            if ate is None or await self._planilha_velha(ate, week_key):
                return

            msg = (
                "**Cobrança Semanal de Energia — XnoMercy**\n\n"
                "Olá {player}, você tem uma dívida de **{divida} energia** com a guild, contando até **{ate}**.\n"
                "Se você depositou depois disso, não precisa fazer nada: a próxima planilha acerta a conta.\n"
                "Se ainda não depositou, regularize sua situação o mais breve possível.\n\n"
                "— Liderança XnoMercy"
            )
            sent = await self._send_notifications(msg, semana=week_key)

            await database.run_db(_gravar_site_config, 'energy_weekly_last_sent', week_key)

            print(f'[energy] Cobrança semanal enviada para {sent} devedores')
        except Exception as e:
            print(f'[energy] Erro weekly_check: {e}', file=sys.stderr)
            self._record_failure('weekly_check')
            await self._alert_once('weekly_check', str(e))

    @weekly_check.before_loop
    async def before_weekly_check(self):
        await self.bot.wait_until_ready()

async def setup(bot):
    await bot.add_cog(EnergyNotifications(bot))
