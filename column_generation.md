# はじめに
この記事では典型的なシフトスケジューリングに対し、列生成法（＋分枝価格法）を扱います。

列成法に関する良質な日本語の解説記事はすでにあります[^1],[^2]が、シフトスケジューリングに対するものは、概説のようなものが多かったので、自身の勉強を兼ねてこの記事を書くことにしました。また、分枝価格法に関する具体的な解説も少なかったので、併せて取り扱います。

実装はpythonでライブラリにpyscipoptを用いました[^impl]。
また実装はgithubにあります[^github]

# シフトスケジューリング
## 日付ごとに従業員にシフトをアサインする定式化
比較対象として一般的な（？）混合整数計画問題としての定式化を行います。従業員$e$に日付$d$でシフト$s$を割り当てるとき$x_{e,d,s} = 1$（そうでなければ$x_{e,d,s} = 0$）、また、従業員$e$が日付$d$で休日のとき$y_{e,d}=1$（そうでなければ$y_{e,d}=0$）として、以下のように定式化します。
```math
\begin{align}
& \text{min.} && \sum_{d \in D, s \in S} (\eta^{lower}_{d,s} + \eta^{upper}_{d,s}) + \sum_{e \in E,d \in D,s \in S} \epsilon_{e,d,s} x_{e,d,s} && \\

& \text{s.t.} && \sum_{s \in S} x_{e,d,s} + y_{e,d} = 1 && \forall e \in E,\ d \in D \\

& && n^{lower}_{d,s} - \eta^{lower}_{d,s} \leq \sum_{e \in E} x_{e,d,s} \leq n^{upper}_{d,s} + \eta^{upper}_{d,s} && \forall s \in S,\ d \in D \\

& && \sum_{t=0}^{5} \sum_{s \in S} x_{e,d+t,s} \leq 5 && \forall e \in E,\ d \in D_{6} \\

& && \sum_{t=0}^{2} x_{e,d+t,s} \leq 2 && \forall e \in E,\ d \in D_{3},\ s \in S^{prohibit} \\

& && \sum_{t=0}^{2} y_{e,d+t} \leq 2 && \forall e \in E,\ d \in D_{3} \\

& && x_{e,d,\mathrm{night}} + x_{e,d+1,\mathrm{day}} \leq 1 && \forall e \in E,\ d \in D_{2} \\

& && \sum_{d \in D} y_{e,d} \geq 10 && \forall e \in E  \\

& && \sum_{d \in D} x_{e,d,s} \leq m_{e,s} && \forall e \in E, s \in S \\

& && x_{e,d,s} \in \{0, 1\} && \forall e \in E,\ d \in D,\ s \in S \\
& && y_{e,d} \in \{0, 1\} && \forall e \in E,\ d \in D \\
& && \eta^{lower}_{d,s},\ \eta^{upper}_{d,s} \geq 0 && \forall d \in D, s \in S \\
\end{align}
```

ただし、従業員集合$E$、日付集合$D$、シフト集合$S$です。また、$D_{k} := \{ d \in D \mid d+k-1 \in D \}$であり、$S^{prohibit}$は3日連続の実行が禁止されるシフトの集合です（夜勤など）。
$\eta^{lower}_{d,s}$と$\eta^{upper}_{d,s}$はそれぞれシフト過不足が発生したときのペナルティ変数です。

$\epsilon_{e,d,s}$は従業員$e$を日付$d$のシフト$s$へ割り当てるコストです。サンプル生成器では対称性を崩すため、これらを$10^{-5}$から$2\times 10^{-5}$の範囲（両端を含む）で決定的に設定します。90人・31日でも割当コストの合計上限は$2\times10^{-5}\times90\times31<1$なので、整数値となる不足・超過ペナルティを優先し、その差が同じ解の間で割当コストを比較します。

各目的関数、制約条件の意味は以下の通りです。 \
目的関数(1): シフト過不足数の最小化と, 従業員をアサインする際のコスト \
制約(2): 各従業員、日付において一つのシフトにアサインする制約 \
制約(3): 各シフトの必要人数を守る制約 \
制約(4): 最大5連勤の制約 \
制約(5): 禁止シフト集合は3回連続禁止の制約 \
制約(6): 3連休を禁止する制約 \
制約(7): 夜勤の翌日の日勤を禁止する制約 \
制約(8): 最低10日は休日を取得する制約 \
制約(9): 各従業員のシフト制限回数

※ シフトスケジューリングではその他にも制約が考えられます[^ikegami_book]

制約(7)は夜勤の翌日に日勤を割り当てることを禁止します。日勤の翌日に夜勤を割り当てることは許可します。$D_2$は翌日が計画期間内に含まれる日付の集合です。

## 従業員ごとのシフトパターンを用いた定式化
従業員$e$が実行可能なシフトパターン$p \in P_e$を$\lambda_{e,p}$とします。ただし、$P_e$はパターン集合です。$\lambda_{e,p}=1$のとき、従業員$e$でパターン$p$を採用します（$\lambda_{e,p} = 0$のとき、そのパターンは採用しません）。

## Master Problem (MP)
パターン集合$P_e$は所与のものとして、Master Problem (MP)を考えます。
```math
\begin{align}

& \text{min.} && \sum_{d \in D, s \in S} (\eta^{lower}_{d,s} + \eta^{upper}_{d,s}) + \sum_{e \in E, p \in P_e} c_{e,p} \lambda_{e,p} && \\

& \text{s.t.} && \sum_{p \in P_e} \lambda_{e,p} = 1 && \forall e \in E \\ 

& && n^{lower}_{d,s} - \eta^{lower}_{d,s} \leq \sum_{e \in E, p \in P_e} a_{e,p,d,s} \lambda_{e,p} \leq n^{upper}_{d,s} + \eta^{upper}_{d,s} && \forall d \in D, s \in S \\

& && \lambda_{e,p} \in \{0, 1\} && \forall e \in E, p \in P_e \\
& && \eta^{lower}_{d,s},\ \eta^{upper}_{d,s} \geq 0 && \forall d \in D, s \in S \\
\end{align}
```
ここで$a_{e,p,d,s}$は従業員$e$のパターン$p$が、日付$d$でシフト$s$を行う場合に1、そうでなければ0となる定数です。また、$c_{e,p} = \sum_{d,s} \epsilon_{e,d,s} a_{e,p,d,s}, \forall e \in E, p \in P_e$を満たす定数です。

# 列生成法
## Restricted Master Problem (RMP)
$P'_e \subseteq P_e$と制限したRestricted Master Problem (RMP)を考えます。
```math
\begin{align}

& \text{min.} && \sum_{d \in D, s \in S} (\eta^{lower}_{d,s} + \eta^{upper}_{d,s}) + \sum_{e \in E, p \in P'_e} c_{e,p} \lambda_{e,p} && \\

& \text{s.t.} && \sum_{p \in P'_e} \lambda_{e,p} = 1 && \forall e \in E \\ 

& && n^{lower}_{d,s} - \eta^{lower}_{d,s} \leq \sum_{e \in E, p \in P'_e} a_{e,p,d,s} \lambda_{e,p} \leq n^{upper}_{d,s} + \eta^{upper}_{d,s} && \forall d \in D, s \in S \\

& && \lambda_{e,p} \geq 0 && \forall e \in E, p \in P'_e \\
& && \eta^{lower}_{d,s},\ \eta^{upper}_{d,s} \geq 0 && \forall d \in D, s \in S \\
\end{align}
```

初期列は、各従業員について、その従業員に関する制約を満たすシフトパターンを1つ生成して用います。初期RMPではシフト必要人数の上下限を不足・超過スラックで緩和するため、初期列の生成時にはシフト別必要人数を考慮する必要はありません。

## Dual Restricted Master Problem (DRMP)
RMPを線形緩和した問題に対して、双対変数$w^{geq}_{e}, w^{leq}_{e}, v^{lower}_{d,s}, v^{upper}_{d,s} \geq 0$を用いて、ラグランジュ緩和を行い、有界の条件をつけることでDRMPは以下のようになります。

```math
\begin{align}
& \text{max.} && \sum_{d \in D, s \in S} (v^{lower}_{d,s}n^{lower}_{d,s} - v^{upper}_{d,s} n^{upper}_{d,s}) + \sum_{e \in E}(w^{geq}_{e} - w^{leq}_{e}) && \\

& \text{s.t.} && 1 - v^{lower}_{d,s} \geq 0 && \forall d \in D,\ s \in S \\

& && 1 - v^{upper}_{d,s} \geq 0 && \forall d \in D,\ s \in S \\

& && c_{e,p}  -w^{geq}_{e} + w^{leq}_{e} + \sum_{d \in D, s \in S} (- v^{lower}_{d,s} a_{e,p,d,s} + v^{upper}_{d,s} a_{e,p,d,s}) \geq 0 && \forall e \in E,\ p \in P'_e \\

& && w^{geq}_{e}, w^{leq}_{e} \geq 0 && \forall e \in E \\
& && v^{lower}_{d,s}, v^{upper}_{d,s} \geq 0 && \forall d \in D,\ s \in S \\
\end{align}
```

ここで、DRMPの最適解$(w^{geq^*}_{e}, w^{leq^*}_{e}, v^{lower^*}_{d,s}, v^{upper^*}_{d,s})$を求めたのちに、各従業員に対して、$-w^{geq^*}_{e} + w^{leq^*}_{e} + \sum_{d \in D, s \in S} (\epsilon_{e,d,s} - v^{lower^*}_{d,s} + v^{upper^*}_{d,s})x^{p}_{d,s}$を最小化するパターンをSub-problem（SP）で探索します。もし、各従業員のSPにおいて目的関数値が負になるようなパターンが存在すれば、それを列として$P'_e$に追加して、DRMPを解きなおします。もし、そのようなパターンが存在しなければ、求めた全ての$P'_e$をRMPに加えて、RMPを解くことで近似解を得ることができます。これが列生成法の手順となります[^cm]。

初期の列に関しては、各日のスキル必要人数をスラック変数で緩和しているため、各従業員の制約を考慮していれば十分です[^cm_init]。

## Sub-problem (SP)の定式化
スケジューリング系の問題での価格付け問題は、動的計画法を用いることで求めることが可能です[^nankabunken]。

今回は動的計画法を用いずに、分かりやすさのために、混合整数計画問題として定式化し求解します。従業員ごとのシフトパターンを用いた定式化から、従業員に関連する制約を取り除くことで定式化されます。以下の問題を各従業員$e \in E$に関して解きます。
```math
\begin{align}

& \text{min.} && -w^{geq^*}_{e} + w^{leq^*}_{e} + \sum_{d \in D, s \in S} (\epsilon_{e,d,s} - v^{lower^*}_{d,s} + v^{upper^*}_{d,s}) x^{p}_{d,s} && \\

& \text{s.t.} && \sum_{s \in S} x^{p}_{d,s} + y^{p}_{d} = 1 && \forall d \in D \\

& && \sum_{t=0}^{5} \sum_{s \in S} x^{p}_{d+t,s} \leq 5 && \forall d \in D_{6} \\

& && \sum_{t=0}^{2} x^{p}_{d+t,s} \leq 2 && \forall d \in D_{3},\ s \in S^{prohibit} \\

& && \sum_{t=0}^{2} y^{p}_{d+t} \leq 2 && \forall d \in D_{3} \\

& && x^{p}_{d,\mathrm{night}} + x^{p}_{d+1,\mathrm{day}} \leq 1 && \forall d \in D_{2} \\

& && \sum_{d \in D} y^{p}_{d} \geq 10 && \\

& && \sum_{d \in D} x^{p}_{d,s} \leq m_{e,s} && \forall s \in S \\

& && x^{p}_{d,s} = 1 && \forall d \in D^{fix-1}_{e},\ s \in S^{fix-1}_{e,d} \\
& && x^{p}_{d,s} = 0 && \forall d \in D^{fix-0}_{e},\ s \in S^{fix-0}_{e,d} \\

& && x^{p}_{d,s} \in \{0, 1\} && \forall d \in D,\ s \in S \\
& && y^{p}_{d} \in \{0, 1\} && \forall d \in D \\

\end{align}
```
ここで、$x^{p}_{d,s}$を0もしくは1で固定している制約は、分枝価格法で用います（列生成法のみを考える場合はこの制約は必要ありません）。


# 分枝価格法
分枝価格法では0/1分枝と限定処理を繰り返すことで最適解を求めます[^branch-and-price]。各ノードではRMPの線形緩和に対して列生成法を収束させます（各従業員のSPで被約費用が0以上）。得られたRMPの線形緩和の目的関数値がそのノードの下界となります。一方で、全ての$\lambda_{e,p}$に関して整数解が得られていれば、実行可能な整数解となります。その最適解の目的関数値が暫定解の目的関数値よりも小さければ暫定解を更新し、そのノードを終了します。一方で、$\lambda_{e,p}$に小数解が含まれる場合には、その目的関数値が暫定解の目的関数値よりも小さければ、そのノードから分枝操作を行いますが、下界が暫定解の目的関数値以上であれば、そのノードを終了します（枝刈り）。これを繰り返し、未探索のノードがなくなれば、暫定解が最適解です。

論文中の分枝の方法の一つに、$\lambda_{e,p}$で小数解が得られた場合に、以下の値が小数となる変数を0または1に固定して分枝する方法があります（SPでの変数固定を使用します）[^how-to-branch]。
$$x_{e,d,s} = \sum_{p \in P'_e} a_{e,p,d,s} \lambda_{e,p}$$
分枝対象には、小数となっている$x_{e,d,s}$のうち値が0.5に最も近いものを選びます。同じ距離の変数が複数ある場合は、seed付き乱数で一つを選びます。固定はSPに反映するとともに、固定に反する生成済みの列はRMPから除外します。




```mermaid
flowchart TD
    A[開始: root node を探索キューへ追加] --> B{未探索ノードがある?}
    B -- いいえ --> Z{暫定解がある?}
    Z -- はい --> Z1[暫定解を最適解として終了]
    Z -- いいえ --> Z2[実行可能解なしとして終了]
    B -- はい --> C[ノードを取り出す]
    C --> D[分枝固定に合う既存列を残す]
    D --> E[各従業員に実行可能な初期列があるか確認]
    E -- ない --> P[ノードを枝刈り]
    E -- ある --> F[RMP LPと従業員別SPを反復]
    F --> G{全SPの最小被約費用が許容値以上?}
    G -- いいえ --> H[負の被約費用列を追加]
    H --> F
    G -- はい --> I[LP目的値をノード下界として取得]
    I --> J{rootで暫定解がない?}
    J -- はい --> K[生成済み列の貪欲選択と局所改善から初期上界を取得]
    J -- いいえ --> L{下界が暫定解以上?}
    K --> L
    L -- はい --> P
    L -- いいえ --> M{全てのxが整数?}
    M -- はい --> N[暫定解を改善できれば更新]
    N --> B
    M -- いいえ --> O[値が0.5に最も近い分数xを選択]
    O --> Q[x=0とx=1の子ノードを作成]
    Q --> R[固定に反する既存列を除外し子ノードをキューへ追加]
    R --> B
    P --> B
```


#

[^1]: はじめての列生成法

[^2]: https://zenn.dev/umepon/articles/ff8d2ee3b6d464e24581

[^impl]: コードに関しては数理モデルをAIに渡して書かせました。
[^github]: a
[^ikegami_book]: あああ


[^nankabunken]: aaa
[^branch-and-price]: branch

[^how-to-branch]: 分枝時には得られた解$\lambda_{e,p}$を0もしくは1として分枝すれば良さそうですが、一般的に悪手のようです。0と1で分枝した枝のノード数のバランスが悪くなること、1で分枝した場合は双対問題の上界を変える余地がある一方で、0に固定した場合はそれがないことが理由です。
https://or.stackexchange.com/questions/12790/problems-with-branch-n-price-implementation

[^scip]: 実装上の注意点。線形緩和したRMPをSCIPに渡すことで、線形最適解、双対解を得ることができますが、presolveなどが入ると解くべき問題が変わり（最適値に変化はないです）、得られる双対解が想定と異なるようです。そのため、SoPlex（SCIPにバインド済み）を使うか、presolveを切り、パラメータの設定を行うべきのようです。
https://listserv.zib.de/pipermail/scip/2025-January/004981.html 

[^columngeneration]: 線形計画問題の最適解が存在する場合、実装上はDRMPの最適解を求めなくても問題ありません。強双対性定理より、線形計画問題の最適解と双対問題の最適解は一致します。
