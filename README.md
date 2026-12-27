# PaperExtract

PaperExtract は，学術論文の PDF から本文・表・数式を取り出す Python パッケージです。抽出した文章には原本のページ番号と位置情報が付くので，検索用のデータを作ったあとも，引用したい箇所を元の論文で確認できます。

- **崩れにくい本文抽出**　日本語の段組みや段落の折り返しを整え，PDF で文字化けしやすいギリシャ文字や数式記号（`χ²` や `±` など）をフォントの字形から自動補正します。
- **表と数式の抽出**　表のセル構造と数式の位置をページごとに取り出せます（`layout` オプション）。
- **スキャン PDF・外部 OCR 対応**　Windows 内蔵の OCR に加え，自作スクリプトや外部の OCR・数式認識ツールと連携して処理できます。
- **複数形式の出力**　プレーンテキスト，Markdown，JSON，一括出力（`bundle`）に対応し，CLI・Python のどちらからでも利用できます。

## クイックスタート

Python 3.11 以降を使います。まずは次のコマンドでインストールします。

```bash
git clone https://github.com/TaiyoF/PaperExtract.git
cd PaperExtract
python -m pip install "."
```

論文の PDF をこのフォルダに置き，次の `paper.pdf` を実際のファイル名に置き換えます。

```bash
paperextract paper.pdf -o paper.txt
```

抽出された本文は `paper.txt` に書き出されます。`-o` を省略すると標準出力へ書き出し，`python -m paperextract` でも同じように実行できます。

表と数式もまとめて取り出す場合は，`layout` オプションを追加して `--format bundle` を指定します。

```bash
python -m pip install ".[layout]"
paperextract paper.pdf --tables auto --formulas auto --format bundle -o result
```

`result` フォルダが新規作成され，次の 3 ファイルが出力されます。

- `body.txt`：ページ区切り付きの本文テキスト（UTF-8）
- `body.md`：本文に表と数式の抽出候補を添えた Markdown
- `document.json`：ページ番号・行範囲・座標・警告・ハッシュをまとめた構造化データ

## インストールの選択肢

本文の抽出には，クイックスタートの手順だけで十分です。ほかの機能を使うときは，次のコマンドで必要なパッケージを追加します。

- `python -m pip install ".[layout]"`：表の抽出と数式の位置検出
- `python -m pip install ".[scan]"`：Windows 内蔵 OCR によるスキャン PDF 読み取り（Windows・Python 3.11 専用）
- `python -m pip install ".[review]"`：Docling を使った問題ページの再解析

### 表や数式を多く含む論文の処理を速くする

表の各セルが属する列の判定や，数式と同じ行にある文字を探す処理には，Rust 拡張 `paperextract-accel` を使えます。Rust と Cargo を用意し，リポジトリのルートで，本体を入れた Python 環境から実行します。

```bash
python -m pip install ./native
```

インストール後は，対象の処理で自動的に拡張を使います。通常の Python 版と比較したいときは，Python を起動する前に環境変数 `PAPEREXTRACT_DISABLE_NATIVE` を `1` にしてください。どちらの版も，表の検出には上記の `layout` を使います。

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

表や数式を抽出する場合は `.[layout]` をインストールした環境で実行します。

## 用途別の使い方

### スキャン PDF を読む（Windows 内蔵 OCR）

Windows で読み取る言語のパックを用意し，上記の `scan` をインストールすると，スキャンされた画像ページを内蔵 OCR で読み取れます（本文がなく，1 枚の画像がページの 60% 以上を占めるページが対象です）。

```bash
paperextract paper.pdf --scan-ocr auto -o windows-ocr.txt
```

`--scan-ocr` には `auto`，`ja`，`en` を指定できます。

### 外部の OCR・数式認識スクリプトと連携する

OS を問わず外部ツールを使う場合は，`--scan-command`（スキャンページの文字認識）や `--formula-command`（数式画像から LaTeX への変換）に Python スクリプトや実行ファイルを渡します。

```bash
paperextract paper.pdf --scan-command ./scan.py -o scan.txt
paperextract paper.pdf --formulas auto --formula-command ./formula.py --format json -o paper.json
```

渡すプログラムは，標準入力から PNG 画像を 1 枚受け取り，認識結果の UTF-8 テキストだけを標準出力へ返す形式で実装します。Python API では `scan_recognizer`（スキャン用）と `recognizer`（数式用）に `bytes -> str` の関数を渡します。

### 出版社 XML などの元データと照合する

同じ論文の出版社提供の XML（JATS），HTML，LaTeX ファイルが手元にある場合は，`--companion` で照合できます。複数回指定でき，Python API では `companions=["paper.xml"]` を渡します。

```bash
paperextract paper.pdf --companion paper.xml --format bundle -o checked
```

表題や DOI と本文の一致を確認したうえで，PDF の本文はそのまま残し，見出し・表・数式の照合結果を `json`，`markdown`，`bundle` のいずれかの形式に併記します。

### 抽出結果をキャッシュする

`--cache-dir` を指定すると，抽出結果をローカルにキャッシュして 2 回目以降の処理を省けます。外部の OCR・数式認識スクリプトと併用する場合は，キャッシュを区別するため `--model-id`（Python API では `model_id`）にツールのバージョンや識別子を併せて指定します。

### 問題のあるページを Docling で再解析する

`python -m pip install ".[review]"` とローカルモデルを用意した環境では，`--review docling` を指定できます。警告が出たページや表が崩れたページをオフラインの Docling で再解析し，JSON の `review_text` に追加します（`json` または `bundle` 形式）。

## 主な CLI オプション

- `--format {text,markdown,json,bundle}`：出力形式を指定します（既定：`text`）。`bundle` では `-o` に新規フォルダの指定が必要です。
- `--profile {auto,native,reading}`：本文の読み順モードです。既定の `auto` は日本語の論文で段組みや折り返しを整えます。`native` は PDF に文字が記録された順に読み，`reading` は言語を問わず段落の復元を試みます。
- `--tables {off,auto,all}` / `--formulas {off,auto,all}`：表と数式の抽出モードです（既定：`off`）。`auto` は表や数式がありそうなページだけ，`all` は全ページを処理します。
- `--no-symbol-fixes`：フォントの形に基づく記号の自動補正を無効にします。

## 出力データの仕様

引用元の追跡や他ツールとの連携向けに，各フィールドは次の規則で出力されます。

- **ページ番号と行番号**　`page.number` と行範囲（`start_line`，`end_line`）は 1 始まりで両端を含みます。`page.label` には PDF 側のページラベルが入ります。`body.txt` は空ページも含めて各ページの末尾に改行と改ページ文字（`\n\f`）が付くため，`text.split("\n")` で行番号と対応付けられます。
- **座標（`bbox`）**　回転前のページ左上を原点とするポイント単位の `[左, 上, 右, 下]` です。外部の OCR スクリプトで得た結果（`page.scan["lines"]`）には行ごとの座標がないため，各行の `bbox` は `None` になります。
- **補正前の文字列と履歴**　記号の自動補正を行う前のテキストは `page.raw_text` に，補正した内容は `doc.corrections` に記録されます。
- **OCR・数式認識の扱い**　OCR や数式認識の結果は推定値として記録され，数式の認識結果は本文テキスト（`page.text`）には含めません。

## 精度の検証

バージョン 0.2.0 で英語 86 本・日本語 4 本の公開 PDF（調整用を含む）を検査し，英語の出版社 XML と照合できた表 1,212 行のうち 1,210 行で正規化後の全セルが一致しました（余分な行と見出し階層は採点対象外）。

## 開発テスト

まず，表と数式を扱える環境を作り，Python 版のテストを実行します。

```bash
uv sync --locked --python 3.11 --extra layout
uv run --locked --extra layout pytest -q
```

任意の Rust 拡張（`paperextract-accel`）を有効にしてテストする場合は，`uv sync` の後に `./native` を追加し，`--no-sync` 付きで実行します。

```bash
uv pip install ./native
uv run --no-sync pytest -q
```

ソースを変更したあとは，`uv run --no-sync python tools/check_native.py` で Rust のテストと接続の確認をまとめて実行できます。新しくビルドした拡張を一時フォルダに入れ，その拡張が実際に読み込まれていることを確認してからテストします。

### 速度と抽出結果を比較する

`tools/benchmark.py` は，英語・日本語・数式・表を含む PDF をメモリ上で作り，処理ごとの所要時間を JSON で出力します。手元の論文は使いません。

```bash
uv run --no-sync python tools/benchmark.py --repeat 9 --layout
```

以前のソースコードが別のフォルダにあるときは，`--baseline ../PaperExtract-before` のようにそのフォルダを指定します。両方を同じ環境で交互に実行し，本文，ページ番号，座標，読み順，表の内容などが一致することを確認してから，各処理の中央値を報告します。`columns` はセルを列に割り当てる処理だけの測定です。表を含む PDF 全体の処理時間は `table-extract` で確認できます。
