# シフトスケジューリング

`column_generation.md` の「日付ごとに従業員にシフトをアサインする定式化」を PySCIPOpt で実装しています。不足・超過人数の合計を最小化し、各日1つのシフトまたは休日、最大5連勤、禁止シフトの3連続禁止、3連休禁止、night→day の遷移禁止、最低休日数、従業員ごとのシフト回数上限を扱います。

## 実行方法

```bash
python -m venv .venv
# Windows PowerShell
.venv\Scripts\Activate.ps1
# macOS / Linux
# source .venv/bin/activate
python -m pip install -r requirements.txt
python generate_instance.py
python shift_scheduling.py data/input/sample_instance.json
```

列生成法は次のコマンドで実行できます。

```bash
python column_generation.py data/input/sample_instance.json
```

列生成では各従業員の制約だけを満たす初期パターンを1つずつ作り、必要人数の上下限は不足・超過スラックで緩和します。RMPの線形緩和はPySCIPOptの`LP`インターフェースで解き、双対値を直接取得します。従業員別SPを反復し、負の被約費用を持つ列がなくなると終了します。その後、生成済み列だけを使った整数RMPを解いてExcelに出力します。反復ごとにRMPとSPの求解時間を表示し、最後に各フェーズの合計時間を表示します。

分枝価格法は次のコマンドで実行します。rootで生成済み列から貪欲法と局所改善により初期上界を作り、ノードごとに列生成を収束させて下界で枝刈りし、値が0.5に最も近い分数の割当変数を選んで分枝します。

```bash
python branch_and_price.py data/input/sample_instance.json
```

`--max-nodes`、`--max-column-iterations`、`--time-limit`、`--seed` で探索を制限・再現できます。制限に達した場合は終了状態が `node_limit` または `time_limit` になり、その時点の暫定解を出力します。

サンプルは実行時の年月に対応する1か月分（その月の暦日数）・従業員90人で生成されます。各シフト30人の基準ロスターを内部で組み立て、必要人数を日付・シフトごとに基準ロスターの人数へ厳密一致させます。従業員ごとにシフト回数上限が異なるため対称性が減り、必要人数の範囲にも余裕がありません。基準ロスターが全制約を満たすことを確認して出力するため、実行可能解は存在します。対象年月を指定できます。

```bash
python generate_instance.py --year 2026 --month 2 --employees 90
python shift_scheduling.py data/input/sample_instance.json --time-limit 60
```

解は既定で `data/output/schedule.xlsx` に出力します。`割当表`、`必要人数`、`制約チェック`、`概要` の各シートを作成します。`制約チェック` にはハード制約を解から再計算した結果を記載します。必要人数の上下限は定式化上のソフト制約なので、不足・超過があれば「不足/超過あり」と表示し、目的関数の値にも反映します。出力先は `--output` で変更できます。
通常のILPではSCIPの最適化実行時間をCLIと「概要」シートに表示します。

```bash
python shift_scheduling.py data/input/sample_instance.json --output data/output/my_schedule.xlsx
```

入力データは JSON です。`min_staff` と `max_staff` は日付、シフトの順に人数を指定し、`max_assignments` は従業員、シフトの順に上限を指定します。休日は各従業員・日付のシフト割当がない状態として出力します。

## ファイル

- `shift_scheduling.py`: 入力データの検証、PySCIPOpt モデル、解の表示
- `column_generation.py`: 初期列生成、RMP/SPの反復、生成済み列による整数RMP
- `branch_and_price.py`: ノード探索、列生成、x変数の0/1分枝と枝刈り
- `generate_instance.py`: 決定的なサンプルインスタンスの生成
- `requirements.txt`: Python 依存関係
