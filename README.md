# PaperExtract

PaperExtract は論文 PDF をローカルで読み，本文，表のセル，数式の領域を物理ページや座標に結び付ける Python パッケージです。入力 PDF は変更しません。

## クイックスタート

```bash
git clone https://github.com/TaiyoF/PaperExtract.git
cd PaperExtract
```

リポジトリのルートディレクトリでインストールして本文を抽出します。Python 3.11 以降に対応しています。以下の例は Python 3.11 で確認しています。

```bash
python -m pip install "."
python -m paperextract paper.pdf --format text -o paper.txt
```

`paperextract` コマンドも使えます。既存の出力先は上書きしません。`-o` を省略すると標準出力へ書き出します。

表と数式の位置も記録するには，追加パッケージをインストールし， `bundle` 形式を指定します。`bundle` の出力先には新規ディレクトリを指定してください。

```bash
python -m pip install ".[layout]"
python -m paperextract paper.pdf --tables auto --formulas auto --format bundle -o result
```

## 出力形式

`--format` には `text`，`markdown`，`json`，`bundle` を指定できます。`bundle` は新規ディレクトリに `body.txt`，`body.md`，`document.json` をまとめて出力します。

- `body.txt` は UTF-8 の本文です。空ページも含め，各ページの末尾に LF と改ページ文字が付きます。行番号の対応付けには `text.split("\n")` を使います。
- `body.md` は本文と抽出候補を区別して記録します。
- `document.json` はページ，行範囲，座標，警告，ハッシュを記録します。

## Python API

```python
from paperextract import extract

doc = extract("paper.pdf", tables="auto", formulas="auto")

for page in doc.pages:
    print(page.number, page.text, page.warnings)
    for table in page.tables:
        print(table["bbox"], table["column_headers"], table["rows"])
    for formula in page.formulas:
        print(formula)

markdown_text = doc.markdown
data = doc.as_dict()
```

物理ページ番号 `page.number` と行範囲 `start_line`，`end_line` は 1 始まりで両端を含みます。`page.label` は PDF 側のページラベルです。`bbox` は回転前のページの左上を原点とするポイント単位の `[左, 上, 右, 下]` です。字形照合による補正前の文字列は `page.raw_text` に，記号補正の履歴は `doc.corrections` に入ります。

## 抽出オプション

- `--profile` は既定の `auto` で日本語の段落復元と英語の格納順を基本とします。`native` と `reading` も指定できます。
- `--no-symbol-fixes` は字形照合による記号補正を無効にします。
- `--tables` と `--formulas` はそれぞれ `off` が既定です。`auto` は手掛かりのあるページ，`all` は全ページを処理します。

## OCR と外部認識器

OCR は自動では実行されません。OCR や数式認識の結果は推定と表示され，数式の推定値は本文には含めません。

Windows の Python 3.11 で言語パックを用意し，追加依存を入れると内蔵のスキャン OCR が使えます。本文がなく，1 枚の画像がページの 60% 以上を占めるページを対象とします。

```bash
python -m pip install ".[scan]"
python -m paperextract paper.pdf --scan-ocr auto -o windows-ocr.txt
```

`--scan-ocr` には `auto`，`ja`，`en` を指定できます。

OS に依存せず外部プログラムと連携する場合は，`--scan-command`（ページ画像から本文）や `--formula-command`（切り出した式の画像から LaTeX）を使います。指定したプログラムは画像にアクセスできるため，自分で用意した信頼できるファイルのみを指定してください。

```bash
python -m paperextract paper.pdf --scan-command ./scan.py -o scan.txt
python -m paperextract paper.pdf --formulas auto --formula-command ./formula.py --format json -o paper.json
```

各プログラムは画像 1 枚を PNG バイナリとして標準入力から受け取り，UTF-8 の認識結果だけを標準出力に返します。外部プログラムが返すページ本文には行ごとの座標がないため，行の `bbox` は `None` です。Python API では `scan_recognizer` と `recognizer` に `bytes`（PNG）から `str` を返す関数を渡します。

`--cache-dir` は明示したときだけキャッシュを保存します。キャッシュには本文が含まれます。外部認識器と併用するときは `--model-id`（Python API では `model_id`）に認識処理の版を指定してください。

## 関連ファイル照合と再読

同じ版の JATS XML，HTML，LaTeX がある場合は `--companion` で照合できます。複数回指定でき，Python API では `companions=["paper.xml"]` を渡します。表題や DOI と本文の一致を検査し，引用本文を変えずに見出し，表，数式の照合候補を記録します。`json`，`markdown`，`bundle` で使用できます。

```bash
python -m paperextract paper.pdf --companion paper.xml --format bundle -o checked
```

`--review docling` は `review` 追加依存とローカルモデルを用意した環境で動作します。警告や不揃いな表があるページを再読し，JSON の `review_text` に残します。`json` または `bundle` で使用できます。

## 限界と検証

バージョン 0.2.0 で英語 86 本と日本語 4 本の公開 PDF で検査しています。英語の出版社 XML と照合できる表 1,212 行のうち 1,210 行は，正規化後にすべてのセルが一致しました。これには調整に使用した論文を含みます。余分な行や見出しの階層は採点対象外です。OCR，数式，符号，複雑な表については原本を確認してください。

## 開発テスト

```bash
uv sync --locked --python 3.11 --extra layout
uv run --locked --extra layout pytest -q
```

`tools` による全論文の再測定には別途評価資料が必要であり，配布物には含めていません。
