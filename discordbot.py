import os
import asyncio
import json
import random
import time
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands
from discord import app_commands
import asyncpg
from dotenv import load_dotenv
from openai import AsyncOpenAI, OpenAIError

load_dotenv()

TOKEN = os.getenv("DISCORD_BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
ALLOWED_USERS = {int(x) for x in os.getenv("ALLOWED_USERS", "").split(",") if x}
GUILD_IDS = [111111111111111111, 222222222222222222]  # 仮ID

if not TOKEN or not DATABASE_URL or not OPENAI_API_KEY or not ALLOWED_USERS:
    raise RuntimeError("env足りてません")

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)
openai_client = AsyncOpenAI(api_key=OPENAI_API_KEY)

CREATE_TABLE_SQL = [
    """
    CREATE TABLE IF NOT EXISTS users (
        id SERIAL PRIMARY KEY,
        discord_id TEXT UNIQUE,
        skill_level FLOAT DEFAULT 1,
        streak INT DEFAULT 0,
        total_solved INT DEFAULT 0,
        solve_times FLOAT[] DEFAULT '{}',
        difficulty_preferences JSONB DEFAULT '{"logic":1,"math":1,"word":1,"pattern":1}'
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS puzzles (
        id SERIAL PRIMARY KEY,
        genre TEXT,
        difficulty INT,
        question TEXT,
        answer TEXT,
        created_at TIMESTAMP DEFAULT now(),
        UNIQUE (genre, difficulty, question)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS puzzle_history (
        id SERIAL PRIMARY KEY,
        user_id INT REFERENCES users(id),
        puzzle_id INT REFERENCES puzzles(id),
        genre TEXT,
        difficulty INT,
        correct BOOL,
        solve_time FLOAT,
        solved_at TIMESTAMP DEFAULT now()
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS active_challenges (
        user_id INT UNIQUE REFERENCES users(id),
        puzzle_id INT REFERENCES puzzles(id),
        started_at TIMESTAMP DEFAULT now()
    );
    """
]

async def setup_db():
    conn = await asyncpg.connect(DATABASE_URL)
    for sql in CREATE_TABLE_SQL:
        await conn.execute(sql)
    await conn.close()

class DBManager:
    def __init__(self):
        self.pool = None

    async def init(self):
        self.pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)

    async def get_or_create_user(self, discord_id):
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM users WHERE discord_id = $1", str(discord_id)
            )
            if not row:
                await conn.execute(
                    "INSERT INTO users (discord_id) VALUES ($1)", str(discord_id)
                )
                row = await conn.fetchrow(
                    "SELECT * FROM users WHERE discord_id = $1", str(discord_id)
                )
            return dict(row)

    async def update_user(self, discord_id, updates):
        if not updates:
            return
        fields = []
        values = []
        for i, (k, v) in enumerate(updates.items(), start=2):
            fields.append(f"{k} = ${i}")
            values.append(v)
        sql = f"UPDATE users SET {', '.join(fields)} WHERE discord_id = $1"
        async with self.pool.acquire() as conn:
            await conn.execute(sql, str(discord_id), *values)

    async def save_puzzle(self, puzzle):
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO puzzles (genre, difficulty, question, answer)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (genre, difficulty, question) DO UPDATE SET answer = EXCLUDED.answer
                RETURNING id
                """,
                puzzle["genre"], puzzle["difficulty"], puzzle["question"], puzzle["answer"]
            )
            return row["id"]

    async def get_cached_puzzle(self, genre, difficulty, user_id):
        offset = random.randint(0, 10)
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT id, genre, difficulty, question, answer
                FROM puzzles p
                WHERE p.genre = $1
                  AND p.difficulty = $2
                  AND NOT EXISTS (
                        SELECT 1 FROM puzzle_history h
                        WHERE h.puzzle_id = p.id AND h.user_id = $3
                  )
                OFFSET $4 LIMIT 1
                """,
                genre, difficulty, user_id, offset
            )
            return dict(row) if row else None

    async def start_challenge(self, user_id, puzzle_id):
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO active_challenges (user_id, puzzle_id)
                VALUES ($1, $2)
                ON CONFLICT (user_id) DO UPDATE SET puzzle_id = EXCLUDED.puzzle_id, started_at = now()
                """,
                user_id, puzzle_id
            )

    async def end_challenge(self, user_id):
        async with self.pool.acquire() as conn:
            await conn.execute("DELETE FROM active_challenges WHERE user_id = $1", user_id)

    async def is_active(self, user_id):
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT 1 FROM active_challenges WHERE user_id = $1", user_id
            )
            return bool(row)

    async def log_history(self, user_id, puzzle_id, genre, difficulty, correct, solve_time):
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO puzzle_history
                (user_id, puzzle_id, genre, difficulty, correct, solve_time)
                VALUES ($1, $2, $3, $4, $5, $6)
                """,
                user_id, puzzle_id, genre, difficulty, correct, solve_time
            )

    async def fetch_recent_history(self, user_id):
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM puzzle_history
                WHERE user_id = $1
                ORDER BY solved_at DESC
                LIMIT 100
                """,
                user_id
            )
            return [dict(r) for r in rows]

    async def weekly_rankings(self, start, end):
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                WITH base AS (
                    SELECT
                        user_id,
                        solved_at,
                        correct,
                        ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY solved_at)
                        - ROW_NUMBER() OVER (PARTITION BY user_id, correct ORDER BY solved_at) AS grp
                    FROM puzzle_history
                    WHERE solved_at >= $1 AND solved_at < $2
                ),
                streaks AS (
                    SELECT user_id, COUNT(*) AS streak
                    FROM base
                    WHERE correct = TRUE
                    GROUP BY user_id, grp
                ),
                max_streak AS (
                    SELECT user_id, MAX(streak) AS max_streak
                    FROM streaks
                    GROUP BY user_id
                ),
                corrects AS (
                    SELECT user_id, COUNT(*) AS correct_count
                    FROM puzzle_history
                    WHERE solved_at >= $1 AND solved_at < $2 AND correct = TRUE
                    GROUP BY user_id
                )
                SELECT
                    c.user_id,
                    c.correct_count,
                    COALESCE(ms.max_streak, 0) AS max_streak
                FROM corrects c
                LEFT JOIN max_streak ms USING (user_id)
                ORDER BY correct_count DESC
                LIMIT 10;
                """,
                start, end
            )
            return [dict(r) for r in rows]

db = DBManager()

PROMPT_TEMPLATE = (
    "あなたは日本語の謎解きクリエイターです。\n"
    "出題ジャンル: {genre}\n"
    "難易度: {difficulty}\n"
    'JSON形式で1問生成してください。\n'
    '{"question": "問題文", "answer": "正解"}\n'
    "他の語句を含めずJSONのみ出力してください。"
)

async def generate_puzzle(genre, difficulty, model="gpt-4o"):
    try:
        response = await openai_client.chat.completions.create(
            model=model,
            response_format={"type": "json_object"},
            messages=[
                {
                    "role": "system",
                    "content": PROMPT_TEMPLATE.format(genre=genre, difficulty=difficulty)
                }
            ],
            timeout=30,
            temperature=1.0,
            max_tokens=256
        )
    except (asyncio.TimeoutError, OpenAIError) as e:
        raise RuntimeError(f"OpenAI API Error: {e}")

    try:
        data_raw = response.choices[0].message.content
        data = json.loads(data_raw)
        if not (data.get("question") and data.get("answer")):
            raise ValueError("question/answer 無し")
    except Exception as e:
        raise RuntimeError(f"AIレスポンスエラー: {e}\nOpenAI: {repr(data_raw)}")
    return {
        "genre": genre,
        "difficulty": difficulty,
        "question": data["question"].strip(),
        "answer": data["answer"].strip()
    }

JST = timezone(timedelta(hours=9))

def week_range():
    now = datetime.now(JST)
    start = now - timedelta(days=now.weekday())
    start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=7)
    return start, end

def calc_title(user, weekly_correct, weekly_streak, avg_time):
    if weekly_correct >= 10 and weekly_streak >= 5:
        return "週刊ダブルクラウン"
    if weekly_correct >= 10:
        return "今週の解答王"
    if weekly_streak >= 5:
        return "連勝ジャンキー"
    if user["streak"] >= 20:
        return "絶対王者"
    if user["total_solved"] >= 100:
        return "謎解きレジェンド"
    if avg_time and avg_time < 30:
        return "秒速の閃き"
    return "挑戦者"

panel_view_instance = None

class PuzzleBot(commands.Cog):
    def __init__(self, bot_):
        self.bot = bot_

    async def cog_load(self):
        await db.init()

    @app_commands.command(name="quiz", description="謎解きパネル表示")
    @app_commands.guilds(*GUILD_IDS)
    async def cmd_panel(self, interaction: discord.Interaction):
        if interaction.user.id not in ALLOWED_USERS:
            await interaction.response.send_message("⛔ 管理者限定", ephemeral=True)
            return
        embed = discord.Embed(
            title="進化する謎解きBot",
            description="ボタンで挑戦/成績/ランキングが見られます",
            color=0x2D98DA
        )
        await interaction.channel.send(embed=embed, view=panel_view_instance)
        await interaction.response.defer()

    async def quiz_start(self, interaction: discord.Interaction):
        user_id = interaction.user.id
        user_row = await db.get_or_create_user(user_id)
        if await db.is_active(user_row["id"]):
            view = CancelView(user_id)
            await interaction.response.send_message(
                "すでにクイズ進行中です。中止ボタンでキャンセルしてください。",
                ephemeral=True,
                view=view
            )
            return

        prefs = user_row["difficulty_preferences"]
        if isinstance(prefs, str):
            prefs = json.loads(prefs)
        genre = max(prefs, key=lambda k: prefs[k])
        skill = round(user_row["skill_level"])
        difficulty = max(1, min(skill, 5))

        puzzle = await db.get_cached_puzzle(genre, difficulty, user_row["id"])
        if puzzle:
            puzzle_id = puzzle["id"]
        else:
            model = "gpt-4o"
            await interaction.response.send_message("問題作成中…", ephemeral=True)
            puzzle = await generate_puzzle(genre, difficulty, model=model)
            puzzle_id = await db.save_puzzle(puzzle)

        await db.start_challenge(user_row["id"], puzzle_id)

        embed = discord.Embed(
            title="🧩 謎解きチャレンジ",
            description=puzzle["question"],
            color=0x2D98DA
        )
        embed.add_field(name="難易度", value=f"★{'★'*puzzle['difficulty']}", inline=True)
        embed.add_field(name="ジャンル", value=genre, inline=True)
        embed.add_field(name="スキル", value=f"Lv.{user_row['skill_level']:.1f}", inline=True)
        try:
            await interaction.response.send_message(embed=embed, ephemeral=True, view=CancelView(user_id))
        except discord.InteractionResponded:
            await interaction.followup.send(embed=embed, ephemeral=True, view=CancelView(user_id))

        def check(msg):
            return msg.author.id == user_id and msg.channel.id == interaction.channel.id

        try:
            start_t = time.time()
            msg = await bot.wait_for("message", timeout=300, check=check)
            solve_time = time.time() - start_t
            correct = msg.content.strip() == puzzle["answer"]
        except asyncio.TimeoutError:
            await interaction.followup.send("⏰ 時間切れ", ephemeral=True)
            await db.end_challenge(user_row["id"])
            return
        finally:
            await db.end_challenge(user_row["id"])

        new_streak = user_row["streak"] + 1 if correct else 0
        new_skill = user_row["skill_level"]
        if correct:
            bonus = 0.2 if solve_time < 30 else 0.1 if solve_time < 60 else 0
            new_skill = min(5, user_row["skill_level"] + bonus)
        else:
            new_skill = max(1, user_row["skill_level"] - 0.1)
        prefs[genre] = prefs.get(genre, 1) + (0.1 if correct else 0)
        await db.update_user(
            user_id,
            {
                "streak": new_streak,
                "skill_level": new_skill,
                "total_solved": user_row["total_solved"] + (1 if correct else 0),
                "solve_times": (user_row["solve_times"] or []) + [solve_time],
                "difficulty_preferences": prefs
            }
        )
        await db.log_history(
            user_row["id"], puzzle_id, genre, difficulty, correct, solve_time
        )

        result = "🎉 正解！" if correct else "❌ 不正解"
        desc = f"解答時間: {solve_time:.1f} 秒\n"
        if correct:
            desc += f"連続正解: {new_streak} 回"
        else:
            desc += f"正解は {puzzle['answer']} でした"
        embed = discord.Embed(
            title=result,
            description=desc,
            color=0x2ECC71 if correct else 0xE74C3C
        )
        embed.add_field(name="現在レベル", value=f"Lv.{new_skill:.1f}", inline=True)
        embed.add_field(name="総解答数", value=f"{user_row['total_solved'] + (1 if correct else 0)} 問", inline=True)
        await interaction.followup.send(embed=embed, ephemeral=True)

    async def quiz_stats(self, interaction: discord.Interaction):
        user_id = interaction.user.id
        user_row = await db.get_or_create_user(user_id)
        history = await db.fetch_recent_history(user_row["id"])

        attempts = len(history)
        corrects = [h for h in history if h["correct"]]
        correct_cnt = len(corrects)
        avg_time = sum(h["solve_time"] for h in corrects) / correct_cnt if correct_cnt else None

        week_start, week_end = week_range()
        weekly = [h for h in history if week_start <= h["solved_at"] < week_end]
        weekly_correct = sum(1 for h in weekly if h["correct"])
        weekly_streak = 0
        cur = 0
        for h in sorted(weekly, key=lambda x: x["solved_at"]):
            if h["correct"]:
                cur += 1
                weekly_streak = max(weekly_streak, cur)
            else:
                cur = 0

        title = calc_title(user_row, weekly_correct, weekly_streak, avg_time)
        best_genre = max(user_row["difficulty_preferences"], key=lambda k: user_row["difficulty_preferences"][k])

        embed = discord.Embed(title="📊 あなたの統計", color=0x9B59B6)
        embed.add_field(name="称号", value=title, inline=False)
        embed.add_field(name="スキル", value=f"Lv.{user_row['skill_level']:.1f}", inline=True)
        embed.add_field(
            name="正解率",
            value=f"{(correct_cnt/attempts*100):.1f}%" if attempts else "0%",
            inline=True,
        )
        embed.add_field(
            name="平均解答時間",
            value=f"{avg_time:.1f} 秒" if avg_time else "-",
            inline=True,
        )
        embed.add_field(name="連続正解記録", value=f"{user_row['streak']} 回", inline=True)
        embed.add_field(name="総挑戦", value=f"{attempts} 回", inline=True)
        embed.add_field(name="総正解", value=f"{correct_cnt} 回", inline=True)
        embed.add_field(
            name="得意ジャンル",
            value=f"{best_genre} (Lv.{user_row['difficulty_preferences'][best_genre]:.1f})",
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def quiz_weekly(self, interaction: discord.Interaction):
        week_start, week_end = week_range()
        rows = await db.weekly_rankings(week_start, week_end)

        desc_correct = "**
    async def quiz_weekly(self, interaction: discord.Interaction):
        week_start, week_end = week_range()
        rows = await db.weekly_rankings(week_start, week_end)

        desc_correct = "**🟢 今週の正解数 TOP10**\n"
        desc_streak = "**🔥 今週最大連続正解 TOP10**\n"
        for rank, r in enumerate(rows, start=1):
            member = await bot.fetch_user(int(r["user_id"]))
            desc_correct += f"{rank}. {member.mention} — {r['correct_count']} 回\n"
        for rank, r in enumerate(sorted(rows, key=lambda x: -x["max_streak"]), start=1):
            member = await bot.fetch_user(int(r["user_id"]))
            desc_streak += f"{rank}. {member.mention} — {r['max_streak']} 連続\n"

        embed = discord.Embed(
            title="🏆 週間ランキング",
            description=f"{desc_correct}\n{desc_streak}",
            color=0xFFA500,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

class CancelView(discord.ui.View):
    def __init__(self, user_id):
        super().__init__(timeout=300)
        self.user_id = user_id

    @discord.ui.button(label="中止", style=discord.ButtonStyle.secondary, emoji="🛑", custom_id="cancel_btn")
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("自分専用のボタンやで", ephemeral=True)
            return
        await db.end_challenge(self.user_id)
        try:
            if not interaction.response.is_done():
                await interaction.response.send_message("チャレンジを中止したで", ephemeral=True)
            else:
                await interaction.followup.send("チャレンジを中止したで", ephemeral=True)
        except Exception as e:
            print("[ERROR] CancelView応答:", e)
        self.stop()

class QuizPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label=" クイズ開始", style=discord.ButtonStyle.success, emoji="🎲", custom_id="quiz_start_btn")
    async def _start(self, interaction: discord.Interaction, _: discord.ui.Button):
        if interaction.user.id not in ALLOWED_USERS:
            await interaction.response.send_message("⛔ 管理者限定", ephemeral=True)
            return
        cog = interaction.client.get_cog("PuzzleBot")
        if cog:
            await cog.quiz_start(interaction)
        else:
            await interaction.response.send_message("エラー", ephemeral=True)

    @discord.ui.button(label=" 成績を見る", style=discord.ButtonStyle.danger, emoji="📊", custom_id="stats_btn")
    async def _stats(self, interaction: discord.Interaction, _: discord.ui.Button):
        if interaction.user.id not in ALLOWED_USERS:
            await interaction.response.send_message("⛔ 管理者限定", ephemeral=True)
            return
        cog = interaction.client.get_cog("PuzzleBot")
        if cog:
            await cog.quiz_stats(interaction)
        else:
            await interaction.response.send_message("エラー", ephemeral=True)

    @discord.ui.button(label=" 週間ランキング", style=discord.ButtonStyle.primary, emoji="🏆", custom_id="weekly_btn")
    async def _weekly(self, interaction: discord.Interaction, _: discord.ui.Button):
        if interaction.user.id not in ALLOWED_USERS:
            await interaction.response.send_message("⛔ 管理者限定", ephemeral=True)
            return
        cog = interaction.client.get_cog("PuzzleBot")
        if cog:
            await cog.quiz_weekly(interaction)
        else:
            await interaction.response.send_message("エラー", ephemeral=True)

@bot.event
async def on_ready():
    global panel_view_instance
    print("=== [on_ready] Discord on_ready発火 ===")
    try:
        await setup_db()
        await db.init()
        await bot.add_cog(PuzzleBot(bot))
        panel_view_instance = QuizPanelView()
        bot.add_view(panel_view_instance)
        for gid in GUILD_IDS:
            guild_obj = discord.Object(id=gid)
            await bot.tree.sync(guild=guild_obj)
        print("=== Bot起動完了 ===")
    except Exception as e:
        print("[EXCEPTION in on_ready]", type(e).__name__, e)

async def main():
    await bot.start(TOKEN)

if __name__ == "__main__":
    asyncio.run(main())
