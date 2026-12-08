# RegularPathTest 方法分析与改进方向

本文总结近期围绕 concat oracle、sublanguage construction、Cypher/Neo4j、RDF/SPARQL 和 Kùzu 的讨论，并给出下一阶段提高测试覆盖率的具体方案。

## 1. 原始方法及其语义前提

项目的基本 oracle 是正规路径语言的连接定律。设 $R_G(L)$ 表示图 $G$ 中标签词属于正规语言 $L$ 的端点关系。在 ANY-WALK 语义下：

$$
R_G(L_1L_2)=R_G(L_1)\circ R_G(L_2).
$$

因此可以比较两种查询：

```text
combined:  (a)-[L1/L2]->(c)
split:     (a)-[L1]->(b), (b)-[L2]->(c)
```

ANY-WALK 允许重复节点和重复边，所以一条 $L_1L_2$ walk 可以在词边界分解，两条分别匹配 $L_1$、$L_2$ 的 walk 也可以无条件拼接。这是双向等价成立的关键。

更一般的 sublanguage oracle 是：

$$
L(S)\subseteq L(R)\Longrightarrow R_G(S)\subseteq R_G(R).
$$

这个单调性对 WALK、TRAIL、SIMPLE 等固定路径语义通常都成立，但它本身往往只是一个较弱的 soundness check。要获得较强的故障发现能力，需要同时比较精确 reference，并确保测试图能够区分 $S$ 和 $R$。

## 2. 为什么当前方法在 Neo4j/Cypher 上判别力不足

### 2.1 ANY-WALK 与 TRAIL 的语义错位

Neo4j 的 variable-length relationship 和 QPP 使用 relationship-unique 的 TRAIL 语义。一条路径不能重复使用同一个 relationship。

令 $T_G(L)$ 表示 trail 端点关系。如果 $L_1$、$L_2$ 分别独立求值，则一般只有：

$$
T_G(L_1L_2)\subseteq T_G(L_1)\circ T_G(L_2),
$$

反方向不成立。两个独立 trail 可能共享同一条边，拼接后就不再是 trail。例如图中只有一条 `A` self-loop，取 $L_1=L_2=A$：两个 segment 单独都可匹配，但拼接会重复同一 relationship。

因此，原始的双向 concat equality 不能不加修改地用于 TRAIL 语义。

### 2.2 当前 combined 与 split 实际成为同义查询

当前 Neo4j tester 将 split 写在同一个 chained `MATCH` 中：

```cypher
MATCH (a)-[:T*1..2]->(b)-[:T*1..2]->(c)
```

Neo4j 会跨两个 segment 执行全局 relationship uniqueness，所以这里不是两个独立 trail 关系的普通复合，而是一条全局 edge-distinct path。对于当前同类型区间构造，它与下面的 combined 形式语义等价：

```cypher
MATCH (a)-[:T*2..4]->(c)
```

因此 4,800 个 concat case 全部得到 `combined == split`，更合理的解释是两个变体几乎同义，而不是 oracle 对 Neo4j 具有很强的故障放大能力。它最多能发现 planner 或 lowering 对两个等价语法入口处理不一致的问题。

如果改用两个独立 `MATCH` 或子查询，使 uniqueness scope 重置，则 split 可能严格大于 combined；此时只能使用正确的单向包含关系，不能再断言两者相等。

### 2.3 完整 RPE 在 Cypher 适配中被降维

原始 grammar 包含 sequence、alternation、inverse、`*`、`+`、`?`、bounded repetition 和任意嵌套。当前 Neo4j concat tester 实际只覆盖：

$$
T^{[a,b]}\cdot T^{[c,d]}=T^{[a+c,b+d]},
$$

而且两段必须使用相同 relationship type。这样测试的核心只是长度区间相加，无法生成以下高价值结构：

```text
(A/B)*
A*/B?
(A|B/C)+
(A+ / B)*
嵌套 nullable、alternation、inverse
```

所以更准确的说法不是“Cypher 上 concat 定律错误”，而是当前使用的 Cypher fragment 不是 full RPQ，适配后丢失了大量正规语言结构。

### 2.4 WALK reference 只能检查 Neo4j 的假阳性

当前 `ref.py` 计算 ANY-WALK，而 Neo4j 计算 TRAIL，因此天然有：

$$
Result_{Neo4j}(L)\subseteq Result_{WALK}(L).
$$

检查 `engine result ⊆ WALK reference` 只能发现“连 walk 都不存在”的严重假阳性，无法发现：

- 合法 trail 被漏掉；
- relationship uniqueness 范围错误；
- self-loop、parallel edge 或 cycle 处理错误；
- QPP iteration 错误剪枝；
- 其他 under-approximation。

Neo4j 需要 exact TRAIL reference。其搜索状态至少应包含：

$$
(node,\ NFA\ state,\ used\ relationship\ IDs).
$$

### 2.5 QPP 和 sublanguage campaign 的共同盲区

QPP campaign 主要比较 QPP 与 variable-length relationship 的结果，但两者都使用 relationship uniqueness，也可能共享内部 lowering 或执行逻辑。两边共同出错时，cross-feature equality 无法发现问题。此外，当前 corpus 排除了 alternation、nullable QPP、复杂 predicate、长路径等结构。

Neo4j sublanguage campaign 主要使用：

```text
T^[0,3] ⊆ T^[0,4]
{A}^[1,3] ⊆ {A,B}^[1,3]
```

这些包含关系在 WALK 和 TRAIL 下都直接成立，且通常只改变同一 recursive-expand operator 的参数，所以更接近基础单调性检查。

## 3. 限制在语义网/RDF 结构时的影响

### 3.1 RDF + SPARQL property paths

这是原始方法最自然的目标。RDF 图是带 predicate 标签的有向图，而 SPARQL property path 的 `/` 定义上就是关系复合：

$$
\llbracket r_1/r_2\rrbracket_G=
\llbracket r_1\rrbracket_G\circ\llbracket r_2\rrbracket_G.
$$

SPARQL property paths 使用 walk/reachability 风格语义，不施加 Neo4j 那样的全局 relationship uniqueness，因此 concat equality、sublanguage inclusion 和 NFA reference 可以自然组合。GraphDB 的 `?` 被错误当作 `*` 的 bug 已证明该方法在这个场景具有较强判别力。

SPARQL 1.1 不支持 `{m,n}`，可直接测试的核心 grammar 是：

```text
r ::= iri | ^r | r/r | r|r | r* | r+ | r?
```

### 3.2 RDF 数据导入 Neo4j 并不会改变 Cypher 语义

把 RDF triple 映射为：

```cypher
(subject)-[:predicate]->(object)
```

不会改变 Neo4j 的 TRAIL 语义、Cypher 的表达能力或 uniqueness scope。真实 RDF 图也可能包含 `owl:sameAs` 环、`rdfs:subClassOf` 环、self-loop 和社交关系环，因此 WALK/TRAIL 差异仍然存在。

只有进一步把图限制为 DAG 时，有向 walk 才不会重复节点或边，从而在该图类上有 `WALK = TRAIL = SIMPLE`。这可以作为基线，但会排除 Neo4j 最值得测试的 cycle、edge reuse 和 uniqueness 边界。

### 3.3 推理语义需要单独控制

在 GraphDB、Jena、Virtuoso 等 RDF 系统中，RDFS/OWL entailment 可能引入隐含三元组，从而扩大 property-path 结果。建议分两阶段测试：

1. 关闭推理，只测试显式三元组和 path evaluator；
2. 开启固定 entailment regime，reference 先计算相同闭包，再执行 NFA reachability。

同时统一 default/named graph、blank node、系统 vocabulary、namespace filter 和 inferred triple 的处理。

## 4. 为什么 Kùzu 除 K1 外没有发现更多错误

Kùzu 与 Neo4j 的情况不同。Kùzu 的 recursive pattern 使用 ANY-WALK，因此原始 concat oracle 在语义上是正确且有判别力的。没有发现更多错误主要是 coverage 边界造成的。

### 4.1 小图没有触及 30-hop 边界

早期图通常不超过约 12 个节点，端点可达性往往在 11 跳以内就能见证，而 Kùzu 的内部上限是 30。无论增加多少相似随机 seed，都不会观察到该边界。

改用 35、45、60 节点的长 chain 后，立即发现了 K1：无界 `*0..`、`*1..` 静默等价于上界 30 的查询，超过 30 跳的端点全部丢失。

### 4.2 可表达 fragment 仍然较窄

当前主要测试：

```cypher
(x)-[:A|B|...*lo..hi]->(y)
```

以及少量 segment chain。它无法表达 MillenniumDB/GraphDB 上容易触发错误的任意嵌套 RPE，因此 parser、nullable elimination、nested quantifier、automaton construction 等 bug surface 没有被覆盖。

### 4.3 大规模随机 campaign 主动避开了已知边界

后来的随机 campaign 使用有界递归、`hi <= 12`，并跳过预估 walk 数量超过阈值的查询。这保证了长期运行的稳定性，但也排除了：

- K1 所需的无界和 31+ hop；
- 高分支、高压力和路径爆炸形状；
- 可能触发资源或 planner 边界的问题。

因此数百万 bounded case 全部通过，只能说明 Kùzu 在短、有界、结构简单的 ANY-WALK fragment 上较为可靠。

### 4.4 DISTINCT endpoint comparison 隐藏路径级错误

当前主要比较端点集合。如果引擎本应返回多条路径但只找到其中一条，只要端点仍存在，测试就会通过。这会隐藏 path binding、multiplicity、relationship list、路径顺序、length 和部分路径漏解问题。

## 5. 如何利用 sublanguage construction 增加 coverage

核心目标不是增加相似 testcase 数量，而是同时增加语言结构、嵌套上下文、图区分能力和执行路径覆盖。

### 5.1 使用安全的结构限制规则

可用的 restriction 包括：

```text
Alternation:     A|B|C  -> A|C
Label set:       {A,B,C}^[l,u] -> {A,C}^[l,u]
Interval:        A^[0,6] -> A^[2,4]
Quantifier:      X* -> X+ | X? | X
                 X+ -> X
                 X? -> X
Bounded repeat:  X{0,5} -> X{2,3}
```

不要使用一般不成立的 sequence prefix-cut。例如从 `A/B` 得到 `A` 通常不满足 $L(A)\subseteq L(A/B)$。

### 5.2 将 restriction 嵌入任意 context

若 $S\subseteq R$，正规运算的单调性允许构造：

$$
A/S/B\subseteq A/R/B,
$$

$$
S|C\subseteq R|C,
$$

$$
S^*\subseteq R^*,\quad S^+\subseteq R^+.
$$

因此同一个基础限制 `A ⊆ A|B` 应被嵌入不同父上下文和深度：

```text
X/A/Y?             ⊆ X/(A|B)/Y?
X/A?/Y             ⊆ X/(A|B)?/Y
(X/A)*             ⊆ (X/(A|B))*
^A/X               ⊆ ^(A|B)/X
```

GraphDB G1 表明，operator 单独正确并不代表它在复杂 active-state context 中正确，因此“被限制节点类型 × 父 operator × 嵌套深度”应成为主要 coverage 指标。

### 5.3 用自动机验证包含性和严格性

每个候选对都应通过两个检查：

$$
L(S)\setminus L(R)=\varnothing,
$$

$$
L(R)\setminus L(S)\neq\varnothing.
$$

第一个证明包含关系 sound，第二个证明它是严格包含。使用 NFA/DFA product BFS 可以同时得到：

- `common_word`：$w_C\in L(S)\cap L(R)$；
- `delta_word`：$w_\Delta\in L(R)\setminus L(S)$。

这比依赖手写 mutation 规则安全，也能避免把只在某一张图上碰巧满足 endpoint inclusion 的错误变换当作语言包含。

### 5.4 根据 separating word 合成图区分器

旧流程是“随机图 + 随机 $S\subset R$”，很多情况下虽然语言严格包含，但在该图上：

$$
R_G(S)=R_G(R),
$$

导致 testcase 没有区分力。

推荐流程：

```text
生成 S ⊂ R
  -> 自动机证明严格包含
  -> 提取 common_word 和 delta_word
  -> 根据 witness word 合成路径
  -> 加入 cycle、dead branch、diamond 等噪声
  -> 运行 engine 与 reference
```

合成图至少保证：

```text
Reference(S) 非空
Reference(R) - Reference(S) 非空
```

这样每个 case 都会真正区分 $S$ 与 $R$。

### 5.5 从 pair 扩展为 inclusion chain 和 diamond

构造语言链：

$$
L_0\subsetneq L_1\subsetneq L_2\subsetneq L_3,
$$

例如：

```text
L0 = A^[2,2]
L1 = A^[1,3]
L2 = (A|B)^[1,3]
L3 = (A|B)^[0,∞)
```

检查：

```text
E(L0) ⊆ E(L1) ⊆ E(L2) ⊆ E(L3)
```

还可构造 inclusion diamond，使一次图加载覆盖多个 mutation 方向和 planner 参数组合。

### 5.6 使用更强的三层 oracle

对每个 $S\subsetneq R$，同时检查：

$$
Engine(S)=Reference(S),
$$

$$
Engine(R)=Reference(R),
$$

$$
Engine(R)\setminus Engine(S)=
Reference(R)\setminus Reference(S).
$$

仅检查 `Engine(S) ⊆ Engine(R)` 容易被共同错误掩盖；差分集合检查能显著增强判别力。

## 6. 针对不同引擎的 construction 策略

### 6.1 SPARQL/RDF 引擎

使用 full property-path AST，重点覆盖：

- alternation branch restriction；
- optional/star/plus 的相互限制；
- inverse；
- restriction 的任意深度嵌入；
- nullable 与非-nullable 边界；
- operator 父子组合。

图应包含 self-loop、cycle、diamond、hub、inverse 往返路径、blank-node chain 和相同节点对上的不同 predicate。

### 6.2 Kùzu

将语言表示为 segment chain：

$$
(\Sigma_1)^{I_1}/(\Sigma_2)^{I_2}/\cdots/(\Sigma_k)^{I_k}.
$$

若每个位置满足 $\Sigma_i^S\subseteq\Sigma_i^R$ 且 $I_i^S\subseteq I_i^R$，则整个 chain 保持包含。重点构造：

```text
R = [:A|B*0..4] / [:C|D*1..5]
S = [:A*1..3]   / [:C*2..4]
```

围绕 K1 建立边界 lattice：

```text
A*0..29 ⊂ A*0..30 ⊂ A*0..
A*1..29 ⊂ A*1..30 ⊂ A*1..
A*30..30 ⊂ A*0..30 ⊂ A*0..
```

配合长度 29、30、31、32、59、60、61 的 chain、reverse chain、cycle 和 diamond。还应测试多个 segment 的总长度超过 30，以判断 cap 是 per-segment 还是 global。

进一步增加 path-level oracle：比较 `length(r)`、relationship sequence、path multiplicity，而不仅是 DISTINCT endpoints。

### 6.3 Neo4j

使用 exact TRAIL reference，重点生成 self-loop、parallel relationships、2-cycle、重复节点但不重复边的合法 trail。分别测试：

- 同一 `MATCH` 的全局 uniqueness；
- 多个 `MATCH`/子查询的 uniqueness reset；
- QPP repetition；
- type-expression restriction；
- predicate restriction；
- nullable、alternation、negation；
- group/path variables 和 path binding。

对 Neo4j，语言包含仍然可用，但必须保证两边处于相同 path mode 和 uniqueness scope。

## 7. Coverage-guided 调度

为每个 testcase 记录 coverage signature：

```text
engine
mutation kind
restricted AST node kind
parent operator
nesting depth
nullable(S/R)
bounded/unbounded
inverse/alternation present
segment count
graph shape
witness length
reference delta size
query-plan/operator signature
```

保留产生新 signature 的 seed，并给予更高 mutation energy；重复 signature 降低权重。优先选择 `Reference(R)-Reference(S)` 非空且大小适中的 case。若 delta 为零，除非覆盖了新的 plan/operator，否则其测试价值较低。

## 8. 推荐实施顺序

建议按以下顺序改造 `rpathtest/sublang_tester.py`：

1. 删除不安全的 sequence prefix-cut；
2. 增加自动机语言包含与严格性验证；
3. 返回 `common_word` 和 `delta_word`；
4. 根据 witness word 合成 distinguishing graph；
5. 把 restriction 应用到任意 AST path；
6. 增加 context embedding；
7. 从 pair 扩展为 inclusion chain/diamond；
8. 增加 SPARQL、Kùzu、Neo4j 的 engine-specific construction；
9. 增加 exact TRAIL 和 path-level reference；
10. 引入 coverage signature 和 novelty queue；
11. 最后再扩大运行时间和 testcase 数量。

## 9. 总结

原方法在 full-RPQ、ANY-WALK 的 RDF/SPARQL 引擎上最自然，也已实际发现 GraphDB bug。在 Neo4j 上，完整 RPE 被压缩成长度区间和类型集合，同一 `MATCH` 的全局 TRAIL uniqueness 又使 combined/split 近乎同义，加上 WALK reference 只能检查假阳性，因此当前 oracle 判别力不足。

Kùzu 使用 ANY-WALK，所以方法本身有效；K1 证明 targeted boundary graph 和 exact reference 能找到错误。没有发现更多 bug，主要是因为当前 corpus 集中在短、有界、结构简单且只比较端点的 fragment。

下一阶段最重要的转变是：从“生成更多随机 $S\subset R$”改为“自动机证明严格包含、提取区分词、合成必然区分 $S/R$ 的图、嵌入复杂上下文，并以语义差分和执行路径 novelty 驱动 fuzzing”。
