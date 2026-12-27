# PaperExtract

PaperExtract は，学術論文の PDF から本文・表・数式を取り出す Python パッケージです。抽出した文章には原本のページ番号と位置情報が付くので，検索用のデータを作ったあとも，引用したい箇所を元の論文で確認できます。

- **崩れにくい本文抽出**　日本語の段組みや段落の折り返しを整え，PDF で文字化けしやすいギリシャ文字や数式記号（`χ²` や `±` など）をフォントの字形から自動補正します。
- **表と数式の抽出**　表のセル構造と数式の位置をページごとに取り出せます（`layout` オプション）。
- **スキャン PDF・外部 OCR 対応**　Windows 内蔵の OCR に加え，自作スクリプトや外部の OCR・数式認識ツールと連携して処理できます。
- **複数形式の出力**　プレーンテキスト，Markdown，JSON，一括出力（`bundle`）に対応し，CLI・Python のどちらからでも利用できます。

[開発テストと変更箇所の案内](#開発テスト)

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

PaperExtract 0.4.0 は `paperextract-accel` 0.2.0（拡張 API 3）を使います。Rust は行の近傍と列までの距離を計算します。どのセルをどの列に採用するかは常に Python が判定します。拡張がない場合や旧バージョンの場合は Python だけで動作します。拡張を無効にするときは，Python の起動前に環境変数 `PAPEREXTRACT_DISABLE_NATIVE` を `1` にしてください。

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

### 本文と表をほかの文書と同じ形式で扱う

`iter_blocks` は抽出済みの `Document` または `Page` を受け取り，ページごとに本文，表の行，数式候補，図候補を順に返します。PDF の再読込は行いません。

```python
from paperextract import extract, iter_blocks

doc = extract("paper.pdf", tables="auto", formulas="auto", figures=True)
for block in iter_blocks(doc):
    if block.kind == "paragraph":
        print(block.source.page, block.raw_text, block.text)
    elif block.kind == "row":
        for cell in block.cells:
            print(block.source.table, block.source.row, cell.column, cell.text, cell.source.bbox)
```

本文は空白ページを含めて物理ページごとに 1 ブロックです。`raw_text` にページの補正前の文字列，`text` に読み順を整えた本文が入ります。引用の確認には `raw_text` を使います。表の行や認識した数式から原文を推定しません。

ページ番号，ページ内の表番号，行番号，列番号は 1 から始まります。行の `source.bbox` は表全体，セルの `source.bbox` はそのセルの矩形です。座標がない場合は `None` です。空欄は空文字，罫線から横方向の結合を確認できるときは `cell.span` に列数を記録します。上の行から結合された位置にはセルを追加しません。値が少ない行では，他の行の矩形から列を判定します。列を決められない場合は `UserWarning` でページ・表・行を知らせ，その行の中での順番を返します。

`figures=True` を指定すると，埋め込み画像を未確認の図候補として `page.figures` に記録します。ロゴやスキャン画像も含み，線や文字だけで描かれた図は対象外です。数式候補の `text` は認識した LaTeX，未認識なら空文字です。候補の `raw_text=None` は，対応する原文を特定できないことを示します。式番号や認識の詳細は `page.formulas` に残ります。

共通形式の表示には `paperextract.document_blocks.markdown(iter_blocks(doc))` を使えます。既存の `doc.markdown` と CLI は，ページ見出し，表の列見出し，数式候補の書式を保ち，表のセルのエスケープ処理を共通形式と共有します。

## 用途別の使い方

### 元のブロックと補正後の本文を照合する

`extract(..., trace=True)` または `--trace --format json` で，本文のどこがどの規則で変わったかを確認できます。`--format bundle` では `document.json` に記録します。

```python
from paperextract import extract

doc = extract("paper.pdf", profile="reading", trace=True)
for page in doc.pages:
    for block in page.blocks:
        trace = block["trace"]
        for span in trace["spans"]:
            if span["source"] is None:
                continue
            a, b = span["source"]
            x, y = span["output"]
            print(page.number, block["number"], block["bbox"], span["rule"],
                  trace["original"][a:b], "→", page.text[x:y])
```

`source` は記号補正前のブロック内，`output` は読み順や改行を整えた `page.text` 内の文字範囲です。どちらも Python の文字列と同じく，0 から数え，終了位置を含みません。たとえば `superscript` は `2` から `²`，`math-superscript` は `2` から `^{2}` への補正を示します。行全体の範囲と個別の補正範囲は重なることがあります。

分数のように複数の行を組み直した場合は，各行から式全体をたどれます。柱のように本文に出ないブロックでは `spans` が空です。原本のブロック番号と矩形を照合できないときは `original` と `source` が `null`，出力順を照合できないときは `unmapped` が `true` になります。OCR の推定結果には `page.scan` を使います。通常の抽出では `trace` を作りません。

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

0.4.0 では，入力と設定に加え，抽出に使うソースと読み込んだ拡張のハッシュも照合します。従来のキャッシュはそのまま残り，初回に再抽出します。診断の有無も区別します。ハッシュはプロセス内で再利用するため，コードの更新後は Python を起動し直してください。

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

[架空の PDF と正解](tools/accuracy_cases.py)を使い，調整用 4 ページ，評価用 6 ページ，過去の誤りを再現する 4 ページを別々に検査します。`layout` を導入してリポジトリ直下で実行してください。

```bash
uv run --locked --extra layout python tools/check_accuracy.py
uv run --locked --extra layout python tools/check_accuracy.py --set evaluation
```

`--set tuning` は調整用，`--set regression` は回帰試験用です。`--save examples` を付けると新しいフォルダに検査用 PDF が残ります。[採点処理](tools/check_accuracy.py)は，本文の脱落・重複・順序，引用先のページ・行・矩形，表の余分な行・空欄・見出し階層・セル位置，数式の文字列・式番号・矩形を照合します。相違があればページと項目を表示し，終了コード 1 を返します。[採点の検査](tests/test_accuracy.py)では，抽出後の数値や行順などを意図的に変え，誤りを検出できることを確認します。

バージョン 0.2.0 で英語 86 本・日本語 4 本の公開 PDF（調整用を含む）を検査し，英語の出版社 XML と照合できた表 1,212 行のうち 1,210 行で正規化後の全セルが一致しました（余分な行と見出し階層は採点対象外）。

## 開発テスト

### 処理の流れと変更箇所

コマンドの入口は [cli.py](src/paperextract/cli.py) の `main`，Python からの入口は [engine.py](src/paperextract/engine.py) の `extract` です。どちらも `engine` が PDF を開き，ページ単位の処理を呼んで [document.py](src/paperextract/document.py) の `Document` にまとめます。CLI のファイル出力と標準出力は `cli.py` にあります。

- **ページと引用**　物理ページ番号は1から始まり，空白ページも残します。印刷された番号は `label`，補正前の文字列は `raw_text`，引用の基準は本文の `text` です。柱を除くときは `engine._extract_pages` を確認します。`_NativePage` は元のブロックと上付き文字を復元した本文を対にして保持するため，配列の添字を使って別の段落に補正を当てずに済みます。[検査](tests/test_page_blocks.py)
- **読み順と数式**　[reading.py](src/paperextract/reading.py) が行と数式候補を取得し，[reading_order.py](src/paperextract/reading_order.py) が段組み・目次・段落を決めます。添字の開始・入れ子・終了は [paper_math.py](src/paperextract/paper_math.py) の `_MathLine`，位置から分数や式番号を復元する処理は [formula_layout.py](src/paperextract/formula_layout.py) にあります。文字列と範囲の両方を[添字テスト](tests/test_math_lines.py)と[式の復元テスト](tests/test_formula_restoration.py)で確認します。
- **表と座標**　[grid.py](src/paperextract/grid.py) と [tables.py](src/paperextract/tables.py) でセルを割り当てます。空欄と矩形の対応を保ち，回転ページでは `engine._layout` で検出時の矩形を元の PDF 座標に戻します。[検査](tests/test_preservation.py)
- **字形と段落**　[glyphs.py](src/paperextract/glyphs.py) は原本を残して記号を補正します。和文などの段落の組み直しは [prose.py](src/paperextract/prose.py) にあります。
- **数式領域と OCR**　`page.formulas` の矩形と認識に渡す PNG は [formulas.py](src/paperextract/formulas.py)，スキャンの文字認識と行座標は [scans.py](src/paperextract/scans.py) が扱います。外部スクリプトの結果に行座標は付きません。
- **別資料との照合**　[companions.py](src/paperextract/companions.py) は抽出結果に XML などの補足情報を加えます。[review.py](src/paperextract/review.py) は指定時だけ Docling で問題のあるページを再確認します。
- **保存**　[cache.py](src/paperextract/cache.py) の `RULE_INPUTS` は，記号補正・読み順・数式・表などの処理別にファイルを列挙します。どれかが変わると PDF 全体を再抽出します。ソースを取得できない場合はキャッシュを使いません。新しい抽出条件は `engine.extract` の `options` に加えます。[検査](tests/test_cache_rules.py)では分類漏れを調べ，同じバージョンのまま上付きの規則だけを変えて再抽出を確認します。リリース時は [`__version__`](src/paperextract/__init__.py) と [配布設定](pyproject.toml) をそろえ，`uv lock` で `uv.lock` も更新します。

段落読み取りの `READING_API` は 1 です。取り込み先のアプリへ組み込む際は，このリポジトリの同一コミットから `reading_order.py`，`paper_math.py`，`formula_layout.py` をまとめてコピーします。`combine_limits` と `reconstruct` のキーワード引数 `on_merge` は省略できます。[単独動作の検査](tests/test_reader_bundle.py)では，3 ファイルだけを取り出し，従来の呼び出しで本文・行グループ・目次番号・数式を確認します。

行内分数の処理は `getattr(formula_layout, "INLINE_FRACTIONS_VERSION", 1)` で判別できます。

- 2 からは，分母を先に描いた PDF でも分母を式と本文に二重に出力せず，追跡時にも同じ行を一度だけ記録します。[描画順の検査](tests/test_inline_fractions.py)
- 3 では，幅の広い分母だけが本文の近くにある場合も，横線の上に短い分子が一つあり，両方の中心が同じ本文行の高さに収まるときに分数を復元します。分子が複数の断片に分かれる場合や，分母と後続の本文が一行にまとめられた場合は，復元できないことがあります。[幅と位置の検査](tests/test_wide_inline_fractions.py)

`reading_order.ACTUALTEXT_NOTES_VERSION` が 1 の版では，PDF の `/ActualText` が上付きの注番号を `U+0004` に置き換えているとき，`reading.paragraphs` と `profile="reading"` が同じ位置の印字と周囲の文字の大きさ・位置を照合します。注番号と本文が同じ行に入る場合の復元は行頭にある 1 桁の注番号に限られ，上げ幅が小さく前後の本文と 1 行に結合された場合は復元されません。`trace=True` では注番号と後続の式を別々に追えます。印字を確認できない場合は制御文字を残します。`raw_text` と元ブロックの文字列は補正前のままです。[注番号と出典の検査](tests/test_actualtext_notes.py)

### 新しい環境での全件検査

リポジトリ直下で uv を使います。次のコマンドで `uv.lock` の依存関係をそろえ，Ruff，Python の全テスト，Rust の整形検査とテスト，その場でビルドした拡張での同じ Python テストを順に実行します。初回は依存関係の取得が必要です。拡張は一時フォルダに置き，読み込み元を検査します。

```bash
uv run --locked --python 3.11 --extra layout --extra scan python tools/check.py --native
```

検証環境は Windows x64，Python 3.11.9，uv 0.11.7，Rust 1.100.1，maturin 1.17.1，PyMuPDF と PyMuPDF4LLM 2.3 です。`--native` では `uv`，`uvx`，Rust の `cargo` と `rustfmt`，リンカーを使います。`PATH` にない場合は `CARGO_HOME` に Cargo のホーム，`PAPEREXTRACT_TOOLCHAIN_BIN` にリンカーのあるフォルダを指定します。検査時は `CARGO_HOME` 直下の `bin` と後者を検索パスに加えます。必要なパッケージと Cargo の依存関係が保存済みなら，`uv run` と `tools/check.py` の両方に `--offline` を付けられます。

- Rust を使わない場合は `--native` を外します。最初の Python 検査では常に拡張を無効にし，Rust が必要な検査をスキップします。`--native` を付けると，ビルドした拡張で同じ検査を行い，架空 PDF の抽出結果と補正範囲を Python 単独時と照合します。
- `scan` の Windows OCR 検査には Windows，Python 3.11 と対応する言語パックが必要です。利用できない場合はスキップ理由が表示されます。表の `layout` は全件検査に必要です。
- Rust に絞るときは，環境を用意した後に `uv run --no-sync python tools/check_native.py` を実行します。拡張を開発環境に常設する場合は `uv pip install ./native` の後に `uv run --no-sync pytest -q -rs` で確認できます。

### 解析を再利用できる条件

回転角の異なる架空の4ページで，`native` は文字ブロック用の解析を各ページ1回，`reading` と和文の `auto` は別の文字処理条件でも各1回行いました。補正前の原文と補正済みのページは混ぜません。架空の罫線表では，対応版のレイアウト推論を2回から1回に減らしても全矩形と表を含む抽出結果が一致しました。条件の異なる版や失敗時には別に解析します。

```bash
uv run --locked --python 3.11 --extra layout pytest -q tests/test_acceleration.py::test_one_parse_per_text_mode tests/test_layout_reuse.py::test_installed_layout_returns_the_same_boxes_and_table tests/test_reading_order.py::test_reuse_column_order_only_until_the_text_or_geometry_changes
```

### 速度と抽出結果を比較する

`tools/benchmark.py` は，英語・日本語・数式・表を含む PDF をメモリ上で作り，処理ごとの所要時間を JSON で出力します。手元の論文は使いません。

```bash
uv run --no-sync python tools/benchmark.py --repeat 9 --layout
```

以前のソースコードが別のフォルダにあるときは，`--baseline ../PaperExtract-before` のようにそのフォルダを指定します。両方を同じ環境で交互に実行し，本文，ページ番号，座標，読み順，表の内容などが一致することを確認してから，各処理の中央値を報告します。表を含む PDF 全体の処理時間は `table-extract` で確認できます。

セルを列に割り当てる処理だけを Python と Rust で比較する `columns-*` は，JSON の `native` が `false` だと省略されます。`check.py --native` の拡張は検査終了時に消えるので，この比較も行う場合は先に `uv pip install ./native` で開発環境に導入し，`PAPEREXTRACT_DISABLE_NATIVE` を解除してから上記の計測を実行します。
