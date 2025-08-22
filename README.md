# Discord 謎解きパネルBot

## 概要

**AI（GPT-4o）自動生成 × データベース連携で、“本格的な謎解き/クイズ体験”をDiscordサーバー内にパネルUIで提供するBotです。**

- 出題ジャンル・難易度ごとにAIが問題を自動生成
- クイズ挑戦／成績集計／週間ランキングすべてDiscord内で完結
- ユーザーごとのレベル・連続正解・成績も全自動トラッキング
- PostgreSQLでユーザー・問題・履歴・ランキング全管理
- 管理者限定の「挑戦権・成績・ランキング」などもパネルで操作

---

## 主な特徴

- **AI（GPT-4o）による日本語クイズ自動生成**  
  → 毎回新しい謎解き体験ができる！
- **3つの操作が“パネルボタン”で完結**
    - クイズ挑戦（ボタン1つで出題→即採点→成績反映）
    - 成績チェック（自分の統計/称号/スキル/連続記録など全表示）
    - 週間ランキング（正解数/連続正解、上位10名を毎週更新）
- **ユーザーレベル・スキル・得意ジャンルを自動成長/記録**
- **各種DB設計（users, puzzles, puzzle_history, active_challenges）で全イベントを永続化**
- **解答・成績・ランキングすべてEmbedで分かりやすく表示**
- **管理者限定のアクセス権コントロール（ALLOWED_USERSのみ使用可）**

---

## 技術スタック・設計

- **Python3.11 / discord.py / asyncpg / openai / dotenv**
- **PostgreSQL4テーブル（users, puzzles, puzzle_history, active_challenges）**
- **OpenAI GPT-4o APIによる動的問題生成（JSONパース）**
- **スラッシュコマンド・ボタンパネル・Embed UI対応**
- **週間集計はUTC+9（JST）で曜日切替・連続記録も自動計算**
- **環境変数でセキュリティ/アクセス管理・多環境展開も楽々**

---

## 使い方・セットアップ

1. このリポジトリをクローン  
   ```sh
   git clone https://github.com/あなたのユーザー名/リポジトリ名.git
.envファイルを作成し、以下の情報を記入

DISCORD_BOT_TOKEN=xxx
DATABASE_URL=postgresql://xxx
OPENAI_API_KEY=sk-xxxx
ALLOWED_USERS=123456789012345678,987654321098765432


※ALLOWED_USERS はBot管理者DiscordユーザーID（カンマ区切り）
※GUILD_IDSはコード内で直接指定。サーバーIDを書き換え可

依存パッケージをインストール

pip install -r requirements.txt


サーバーにBotを招待し、/quiz コマンドでパネルを表示
ボタンを押してクイズ挑戦＆成績＆ランキングを楽しもう！

作者　しゅん K.
