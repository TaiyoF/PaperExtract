# PaperExtract

PaperExtract は，学術論文の PDF から本文・表・数式を抽出する Python パッケージです。各テキストや表にページ番号と位置情報（座標）を残せるため，論文の検索・引用・LLM への入力前処理に向いています。

- **崩れにくい本文抽出**：日本語の段組みや段落の折り返しを整え，PDF で文字化けしやすいギリシャ文字や数式記号（`χ²` や `±` など）をフォントの形から自動補正します。
- **表と数式の抽出**：表のセル構造と数式の位置をページごとに取り出せます（`layout` オプション）。
- **スキャン PDF・外部 OCR 対応**：Windows 内蔵の OCR に加え，自作スクリプトや外部の OCR・数式認識ツールをつないで処理できます。
- **複数形式の出力**：プレーンテキスト，Markdown，JSON，または一括出力（`bundle`）に対応し，CLI・Python のどちらからでも使えます。

## インストール

Python 3.11 以降が必要です。

```bash
git clone https://github.com/TaiyoF/PaperExtract.git
cd PaperExtract
python -m pip install "."
```

必要に応じてオプション機能（追加パッケージ）を入れてください。

- `python -m pip install ".[layout]"`：表の抽出と数式の位置検出
- `python -m pip install ".[scan]"`：Windows 内蔵 OCR によるスキャン PDF 読み取り（Windows・Python 3.11 専用）
- `python -m pip install ".[review]"`：Docling を使った問題ページの再解析

## クイックスタート

まずは本文だけをテキストファイルへ抽出する最小例です。`-o` を省略すると標準出力へ書き出します。

```bash
paperextract paper.pdf -o paper.txt
```

`python -m paperextract` でも同じように実行できます。

表と数式もまとめて取り出すには，`layout` を入れたうえで `--format bundle` を指定します。

```bash
paperextract paper.pdf --tables auto --formulas auto --format bundle -o result
```

`result` フォルダが作成され，次の3ファイルが出力されます。

- `body.txt`：ページ区切り付きのプレーンテキスト（UTF-8）
- `body.md`：本文に表や数式の抽出結果を添えた Markdown
- `document.json`：ページ番号・行番号・座標・警告・ハッシュをまとめた構造化データ

## Python からの使い方

```python
from paperextract import extract

doc = extract("paper.pdf", tables="auto", formulas="auto")

for page in doc.pages:
    print(f"--- Page {page.number} ---")
    print(page.text)
    for table in page.tables:
        print(table["bbox"], table["column_headers"], table["rows"])
    for formula in page.formulas:
        print(formula)

markdown_text = doc.markdown
data = doc.as_dict()
```

## 用途別の使い方

### スキャン PDF を読む（Windows 内蔵 OCR）

Windows に言語パックを用意し，`pip install ".[scan]"` を入れた環境では，スキャンされた画像ページを内蔵 OCR で読み取れます（本文がなく，1枚の画像がページの60%以上を占めるページが対象です）。

```bash
paperextract paper.pdf --scan-ocr auto -o windows-ocr.txt
```

`--scan-ocr` には `auto`，`ja`，`en` を指定できます。

### 外部の OCR・数式認識スクリプトと連携する

OS を問わず外部ツールを使いたい場合は，`--scan-command`（スキャンページの文字認識）や `--formula-command`（数式画像から LaTeX への変換）に Python スクリプトや実行ファイルを渡します。

```bash
paperextract paper.pdf --scan-command ./scan.py -o scan.txt
paperextract paper.pdf --formulas auto --formula-command ./formula.py --format json -o paper.json
```

渡すスクリプトは，標準入力から PNG 画像を1枚受け取り，認識結果の UTF-8 テキストだけを標準出力に返す形式で実装します。Python API では `scan_recognizer`（スキャン用）と `recognizer`（数式用）に `bytes -> str` の関数を渡します。

### 出版社 XML などの元データと照合する

同じ論文の JATS XML（論文の標準 XML 形式），HTML，LaTeX ファイルが手元にある場合は，`--companion` で指定して照合できます。複数回指定でき，Python API では `companions=["paper.xml"]` を渡します。

```bash
paperextract paper.pdf --companion paper.xml --format bundle -o checked
```

表題や DOI と本文の一致を確認したうえで，PDF の本文はそのまま残し，見出し・表・数式の照合結果を `json`，`markdown`，`bundle` に併記します。

### 抽出結果をキャッシュする

`--cache-dir` を指定すると，抽出結果をキャッシュして2回目以降の処理を省けます。外部の OCR・数式認識スクリプトと併用する場合は，キャッシュを区別するため `--model-id`（Python API では `model_id`）にツールのバージョンや識別子を併せて指定します。

### 問題のあるページを Docling で再解析する

`pip install ".[review]"` とローカルモデルを用意した環境では，`--review docling` を指定できます。警告が出たページや表が崩れたページを Docling で再解析し，JSON の `review_text` に追加します（`json` または `bundle` 形式）。

## 主な CLI オプション

- `--format {text,markdown,json,bundle}`：出力形式を指定します（既定：`text`）。
- `--profile {auto,native,reading}`：本文の読み順モードです。既定の `auto` は日本語の段落を整え，英語は PDF のテキスト順を保ちます。
- `--tables {off,auto,all}` / `--formulas {off,auto,all}`：表と数式の抽出モードです（既定：`off`）。`auto` は表や数式がありそうなページだけ，`all` は全ページを処理します。
- `--no-symbol-fixes`：フォントの形による記号の自動補正を無効にします。

## 出力データの仕様

引用元の追跡や他ツールとの連携向けに，各フィールドは次のルールで出力されます。

- **ページ番号と行番号**：`page.number` と行範囲（`start_line`，`end_line`）は1始まりで両端を含みます。`page.label` には PDF 側のページ番号表記が入ります。`body.txt` は空ページも含めて各ページの末尾に改行と改ページ文字（`\n\f`）が付くため，`text.split("\n")` で行番号と対応付けられます。
- **座標（`bbox`）**：回転前のページ左上を原点とするポイント単位の `[左, 上, 右, 下]` です。外部の OCR スクリプトで得た本文には行ごとの位置情報がないため，行の `bbox` は `None` になります。
- **補正前の文字列と履歴**：記号の自動補正を行う前のテキストは `page.raw_text` に，補正した内容は `doc.corrections` に記録されます。
- **OCR・数式認識の扱い**：OCR や数式認識の結果は推定値として記録され，数式の認識結果は本文テキスト（`page.text`）には含めません。

## 精度の検証

バージョン 0.2.0 で英語 86 本・日本語 4 本の公開 PDF（調整用を含む）を検査し，英語の出版社 XML と照合できた表 1,212 行のうち 1,210 行で正規化後の全セルが一致しました（余分な行と見出し階層は採点対象外）。

## 開発テスト

```bash
uv sync --locked --python 3.11 --extra layout
uv run --locked --extra layout pytest -q
```
