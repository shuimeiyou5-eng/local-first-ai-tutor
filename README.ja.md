# local-first-ai-tutor

AIに「答えが合っているかどうか」の最終判定をさせない家庭教師です。
AIの解説は下書きで、採点は独立した正確な判定で行います。日本の
工業高校生が、自分の受験勉強のために作りました。

![画面例：問題を選ぶ、ヒントを見る、答える、ローカルで採点される](docs/images/ui-screenshot-ja.png)

**状態：初期段階。v0.1.0を2026-12-14に、v0.2.0を2026-12-21に
リリース済みです。** 以下に書いた
中核機能は実装済みでテストも通っており、簡単なローカルWeb画面も
あります。実Ollama接続は、2026-12-16にWindows 11 Proの実機1台で
小型モデル（`qwen2.5:0.5b`、CPUのみ）を使って確認済みです
（[検証レポート](https://github.com/shuimeiyou5-eng/local-first-ai-tutor/issues/1#issuecomment-7756596757)）。
より大きいモデルやGPU環境、他の環境では未検証です。外部の利用実績として
主張できるのは、[Issue #3](https://github.com/shuimeiyou5-eng/local-first-ai-tutor/issues/3)で
報告されたWindows 11でのクイックスタート試行1件だけです。
何ができていて何がまだかは [ROADMAP.md](ROADMAP.md) を見てください。

**解説記事（Zenn）：** [工業高校生が作った、AIに採点を任せないローカル家庭教師](https://zenn.dev/shuimeiyou5_eng/articles/ef69d7f87d8062)
（[English version](https://zenn.dev/shuimeiyou5_eng/articles/ef69d7f87d8062?locale=en)）
— 数学答案の「未判定」設計と、2026-12-16に行ったOllama接続の
初回実機検証の記録です。英語版はZennによるAI翻訳で、誤りを含む
可能性があります。内容は日本語原文が正です。

## 原則

1. **答案は既定ではローカルに留まります。** 答案は既定では本人の
   端末の中に留まります。答案が外に出るのは、本人が外部AIサービス
   向けコピペ依頼文に自分の答えを含めることを明示的に選んだ場合
   だけです（警告表示あり）。要約同期は設計のみで未実装です。
   実装する場合はオプトイン・既定オフ・送信前プレビュー付きに
   します（[PRIVACY.md](PRIVACY.md)参照）。
2. **AIは下書き、確定は独立検証。** AIの解説は常に「下書き」と
   明示します。「verified（検証済み）」になるのは、数学的な同値判定
   や固定正答との照合など、AIに依存しない確認を通ったものだけです。
3. **「未判定」は正式な結果。** 数学の答案を読み取れない・判定
   できないときは `undecided`（未判定）とし、黙って不正解には
   しません。習熟度の計算にも入れません。
4. **AI未接続でも動く。** 採点と今日のクエスト生成は固定正答と
   決定的なルールで動きます。AIは依頼文コピー方式からローカル
   モデルへ差し替え可能な部品です。
5. **推測で埋めない。** 事実は公式情報で確認してから登録します。
   分からないことは分からないと言います。

## 今できること

- 数学の**正確な**同値採点（Fraction係数の有理関数正規化。
  `(x-3)(x-2)` = `x^2-5x+6`、`2^7` = `128`、`1/2` = `0.5` ですが、
  `0` と `0.0000000001` は別物、`x/x` と `1` は定義域が違うため
  検証済み同値にはなりません）。答案の形（因数分解／展開／数値）は
  同値性とは別に判定し、正確な文法の外は暫定判定（verifiedには
  ならない）です。英語採点（空白の揺れは吸収、大文字・小文字は
  既定で区別）、完全一致採点もあり、いずれも `undecided` 状態が
  あります。詳しくは [docs/grading.md](docs/grading.md) へ。
- ローカルWeb画面（日本語／英語切替、標準ライブラリのみ、
  `127.0.0.1` のみに接続受付、スマホ表示対応）：サンプル問題の
  選択、段階ヒント、答案提出と採点結果、今日のクエスト、苦手
  単元の復習リスト。正答はブラウザへのAPI応答に含めず、APIにはセッション
  トークンとループバックのHost/Origin検証（CSRF・DNSリバインディング
  対策）がかかります。
- **自分の問題の追加**：Web画面から問題（問題文、正答、単元、種類
  ―数学／英語／完全一致―、任意のヒント、数学の求める形、英語の
  大文字・小文字の区別）を追加でき、同梱サンプルとまったく同じ
  ように採点・ヒント・クエスト・苦手単元・記録の対象になります。
  追加した問題は自分のPC内のJSONファイル（既定では
  `data/user_problems.json`）に保存されます。gitignoreの対象は
  リポジトリ内のその既定の場所だけなので、カスタムパス
  （`--user-problems`）ではgit管理や同期の対象になる場合が
  あります（最大500問、問題文2000文字まで、正答1000文字まで、
  ヒント10個まで）。正答はブラウザへの応答に含まれないため、
  追加後の編集はできません。直したいときは削除して追加し直して
  ください。同梱サンプルは削除できません。自分で作った問題や、
  利用が認められている問題だけを追加してください。数学の正答は
  それ自体が「正解」と判定できるものである必要があり、未定義の
  答え（`1/0` など）、単位付きの答え（`5 cm` など。文字は変数と
  して読まれます。単位付きは「完全一致」で登録）、求める形に
  合わない答えは登録時に弾かれます。問題を削除すると復習予定も
  破棄され、追加し直しても戻りません。
- 学習記録は自分のPC内のJSONファイル（既定
  `data/learning_records.json`、その既定の場所はgitignore済み）に
  保存。要約のみで、提出した答案自体は保存しません。記録の
  エクスポートには追加した問題は**含まれません**。
  `data/user_problems.json` を別にバックアップしてください。
  CLIエクスポート（`--out`）は新しいファイルだけを作り、既存
  ファイルは上書きしません（`--force` はありません。毎回新しい
  ファイル名を選んでください）
  （手順は [PRIVACY.md](PRIVACY.md)）。データファイルが破損した
  場合はバックアップへ退避され、再起動しても、画面の案内か
  `recover` コマンドで「復旧したファイルを使う」か「空の状態から
  始める」かを明示的に選ぶまで記録・エクスポートは止まります。
  空のデータとして黙って続行することはありません。
- 苦手単元リストと、10分しか無くても計画が作れる決定的な
  クエスト生成。
- AIの手助けは、本人が求めたときだけ：
  - 依頼文コピー方式（問題文が含まれます。答案は既定で含めず、
    含める場合は明示的な選択＋警告表示。外部AIサービスに貼ると
    問題文も送信されます）
  - 設定されたループバックの接続先だけと通信するOllama接続
    （プロキシ無効、リダイレクト拒否）。問題文がその接続先へ
    送られます。その接続先がこのアプリの外で何をするかは、この
    アプリの管理外です。出力は「下書き」と明示し、Ollamaが
    動いていないときは、成功したふりをせず「使えません」と
    表示します。

サンプル問題はPythonパッケージに同梱されているため、インストール
したコピーだけでも動きます。まだ無いもの：アカウントやクラウド
同期、教材ファイルからの自動取り込み、同梱サンプルと自分で追加
した問題以外の教材ライブラリ。
単体テストのGitHub Actionsワークフロー（Windows／macOS／Ubuntu ×
Python 3.10/3.12、新規インストール確認を含む）は2026-12-14にCIで
成功しました。実Ollama接続は、2026-12-16にWindows 11 Proの実機で
`qwen2.5:0.5b`（CPUのみ）を使って実サーバーで確認済みです
（[検証レポート](https://github.com/shuimeiyou5-eng/local-first-ai-tutor/issues/1#issuecomment-7756596757)）。
他のモデル・環境は未検証です。詳しくは [ROADMAP.md](ROADMAP.md) へ。

## 使い方

Python 3.10以上が必要です。外部ライブラリは不要です。

### Windows

1. <https://www.python.org/downloads/> からPythonを入れ、セット
   アップで **「Add python.exe to PATH」** にチェックを入れます。
2. PowerShellを開いて実行します。

```powershell
git clone https://github.com/shuimeiyou5-eng/local-first-ai-tutor.git
cd local-first-ai-tutor
py -m tutor_agent demo
py -m tutor_agent serve
```

`py` が認識されない場合は、代わりに `python` を使ってください。

```powershell
python -m tutor_agent demo
python -m tutor_agent serve
```

3. ブラウザで <http://127.0.0.1:8765/> を開きます。止めるときは
   PowerShellで `Ctrl+C` を押します。

`git` が無い場合は、GitHubからZIPでダウンロードして展開し、
展開したフォルダの中で同じコマンドを実行してください（必要なら `py` の代わりに `python` を使ってください）。

### macOS / Linux

```bash
git clone https://github.com/shuimeiyou5-eng/local-first-ai-tutor.git
cd local-first-ai-tutor
python3 -m tutor_agent demo
python3 -m tutor_agent serve
```

その後 <http://127.0.0.1:8765/> を開きます。自分の教材で勉強
するには、Web画面の「自分の問題を追加」を使ってください。学習
記録と同じ場所の `data/user_problems.json` に保存されます
（`--user-problems PATH` で変更可能）。

### 任意：ローカルOllama

[Ollama](https://ollama.com/) を入れてモデルを取得し
（`ollama pull llama3.1`）、Web画面にモデル名を入れて
「ローカルOllamaに聞く」ボタンを押してください。通信先は自分のPC内の
`127.0.0.1:11434` だけで、ボタンを押したときだけ接続します。

## ライブラリとして使う

```python
from tutor_agent import Problem, UnitProgress, grade, plan_quest

problem = Problem(
    id="math-quadratic-factor-p01",
    unit_id="math-quadratic",
    prompt="Factor x^2 - 5x + 6.",
    expected_answer="(x-2)(x-3)",
    kind="math",
    required_form="factored",
)
print(grade(problem, "(x-3)(x-2)"))   # status="correct", verified=True
print(grade(problem, "I don't know")) # status="undecided", verified=False
```

## 開発

```bash
python3 -m unittest discover -s tests -v
python3 scripts/check_public.py   # 秘密情報・個人情報の混入検査
```

[CONTRIBUTING.md](CONTRIBUTING.md)、[PRIVACY.md](PRIVACY.md)、
[SECURITY.md](SECURITY.md)、[docs/architecture.md](docs/architecture.md)、
[docs/grading.md](docs/grading.md) も見てください。ブラウザE2Eテストは
`tests_e2e/`（Playwright）にあり、CIで実行されます。

## ライセンス

MIT
