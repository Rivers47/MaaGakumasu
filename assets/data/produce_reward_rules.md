# produce_reward_rules.json 术语对照

本文件解释 `produce_reward_rules.json` 里那些缩写英文键名，方便手改规则。
对照表按用途分组；中文列沿用 `agent/produce/selection.py` 里 `LABELS` 的叫法。

## grade 是什么

`grade` 只是一个**序数权重**（不是百分比，也不是品质评分）：`selection.evaluate()` 把各路规则都算成
`(grade, reason)` 丢进一个列表，最后取 `max()`。所以只有同一张卡的规则之间的**相对大小**有意义，
绝对数值没有独立含义——把 70 改成 84 不会让这张卡"好 20%"，只会让它压过"移除障碍牌"这一类规则。

`produce_reward_rules.json` 里的数值和 `selection.py` 里写死的那几条共用一条刻度：

```
94..85  song_rules（偶像专属连携，刻度最高）
89      补固有卡的<资源>费用          ← 代码里写死
82      移除障碍牌                   ← 代码里写死
80..40  profiles（本文件里的主要部分）
77 / 36 回复体力（体力 <40% / 否则）    ← 代码里写死
72      领取可触发 Pアイテム / 道具阈值  ← 代码里写死
55 / 53 饮料增幅 / 追加行动            ← 代码里写死
30      该角色你已经有来源了（重复补厚度） ← 代码里写死
0       没命中（NO_MATCH）
```

- `profiles[].grade`：37 条，取值 40/45/48/50/55/58/60/62/65/66/70/72/74/75/76/78/80
- `song_rules[].grade`：12 条，取值 85/86/87/88/90/92/93/94
- 唯一同分并列：`冰火` 的 `fire:78` 与 `ice:78`，`max()` 取先出现的 `fire`。

## requires_owned 怎么判定

```python
active_roles = set(self.supply)                     # 只有"无条件、无费用"的自有卡才会进 supply
if role in offers and set(goal["requires_owned"]) <= active_roles:
    grade = goal["grade"] if role not in active_roles else 30
```

- **只看有没有，不看几张**：集合包含判断，有 1 张好調来源和有 6 张完全一样。
- 多个条目是 **AND**：`<good+ice>` 要两者都有。
- 供给量用 `max(单张最大量)` 累加，**不是求和**（两张各 +3 只算 3）。这个数量只影响费用/阈值判断
  （`usable()` 里 `supply[role] >= cost`、`p_item_thresholds` 里 `supply[resource] >= min`），
  不影响 `requires_owned`。
- 带 `conditions` 或有 `cost` 的卡**不算来源**。
- 重复补厚度的降档也是**按角色**：一旦有了某一角色的来源，之后该角色所有卡的 grade 都变 30；
  但另一个角色仍然拿满档。所以这套权重真正奖励的是**角色多样性**，不是卡的数量。
- `can_enter_full` 不是卡，是 `full_power_seen`（战斗中进过全力即为真）。

## A. 状态 / 架势角色（`profiles[].role`、`requires_owned`）

| 标识符 | 游戏内日文 | 中文 | 说明 |
|---|---|---|---|
| `good` | 好調 | 好调 | Good Condition 层数 |
| `perfect` | 絶好調 | 绝好调 | Perfect Condition（好調 的上位） |
| `focus` | 集中 | 集中 | 集中 层数 |
| `drive` | やる気 | 干劲 | Motivation |
| `guard` | 元気 | 元气 | Genki 护盾（`genki` / `fixedGenki` 都归到这里） |
| `impression` | 好印象 | 好印象 | Good Impression |
| `charge` | 全力値 | 全力值 | 全力值积累 |
| `fire` | 強気 | 强气 | Strength 架势 |
| `ice` | 温存 | 温存 | Preservation 架势 |
| `delayed_ice` | 次ターン温存 | 下回合温存 | 下一回合才生效的温存 |
| `can_enter_full` | 全力モード可 | — | 全力值达标、可以进 全力（合成出来的，不是卡的角色） |

## B. 转分角色（`X_score` = 消耗 X 换得分）

| 标识符 | 中文 | 说明 |
|---|---|---|
| `score` | 得分 | 直接得分的行 |
| `focus_score` | 集中转分 | 消耗集中得分 |
| `guard_score` | 元气转分 | 消耗元气得分 |
| `impression_score` | 好印象转分 | 消耗好印象得分 |
| `charge_score` | 累计全力值转分 | 随累计全力值放大 |
| `full_score` | 全力输出 | 全力状态下的爆发 |
| `switch_score` | 直接切换成长 | 強気↔温存 切换架势时得分 |

## C. 功能角色

| 标识符 | 中文 | 说明 |
|---|---|---|
| `draw` | 抽牌 | 往手牌加技能卡 |
| `extra` | 追加行动 | 本回合多一次行动 |
| `extend` | 延长回合 | 回合数增加 |
| `heal` | 回复体力 | 体力回复（`stamina` / `fixedStamina` 都归到这里） |
| `hold` | 保留手牌 | 手牌保留到下一回合 |
| `charge_card` | 全力值卡 | 只出现在 `song_rules[].role` |
| `preservation_card` | 温存卡 | 只出现在 `song_rules[].role` |
| `named_target` | 指定目标 | 只出现在 `song_rules[].role`（持有的道具能检索到的那张卡） |

## D. 饮料专用角色（`drink_cases[].roles`）

`double_effect` 效果双倍 · `half_cost` 费用减半 · `nullify_cost` 费用归零 · `exchange_hand` 换手牌 ·
`retrieve` 回收 · `retrieve_intrinsic` 回收固有卡 · `upgrade_hand` 强化手牌 · `score_buff` 得分增益 ·
`random_ssr` 随机 SSR · 以及上面 A/B 里的各种状态角色。

`drink_cases[].requires` 是自解释的英文组合，认识角色名就能读：

| 标识符 | 含义 |
|---|---|
| `small_score_gap` | 只差一点分 |
| `good_needed` / `focus_needed` / `drive_needed` / `impression_needed` | 缺对应状态 |
| `guard_needed` | 缺元气 / 需要保命 |
| `recoverable_hp_missing` | 有可回复的体力缺口 |
| `pay_2_hp_and_*` | 需要付 2 体力做某事（后面接具体条件） |
| `future_start_turns` / `future_end_turns` | 效果落在回合开始 / 回合结束 |
| `intrinsic_in_draw_or_discard_or_cost_window` | 固有卡在抽牌堆 / 弃牌堆 / 费用区间 |
| `usable_hand_target_or_heal` / `usable_redraw_or_heal` / `usable_ice_or_hold_target` | 手上有可用目标 / 可用重抽 / 可用温存目标，否则当回复用 |
| `direct_fire_or_charge_needed` / `direct_ice_or_charge_needed` | 直接缺强气 / 温存，或能靠全力值补 |
| `effective_followup_card` / `one_turn_random_card_useful` | 有能接上的后续卡 / 一次性随机卡有用 |

## E. `p_item_events[].event` — P 道具在什么时点触发

| 标识符 | 中文 | 标识符 | 中文 |
|---|---|---|---|
| `lesson_reward` | 课程奖励时 | `exam_or_audition_start` | 考试 / 试镜开始 |
| `sp_lesson_end` | SP 课程结束 | `exam_or_audition_end` | 考试 / 试镜结束 |
| `lesson_end` | 课程结束 | `special_instruction_start` | 特別指導开始 |
| `class_or_business_end` | 授業 / 营业结束 | `outing_end` | おでかけ结束 |
| `business_end` | 营业结束（NIA） | `shop_selected` | 相談 / 商店进入 |
| `skill_acquired` | 获得技能卡 | `activity_supply_or_gift_selected` | 活動 / 差し入れ选择 |
| `skill_upgraded` | 技能卡强化 | `after_turn_start` | 回合开始后 |
| `skill_exchanged` | 技能卡交换 | | |

`p_item_events` 其余字段：

| 字段 | 含义 |
|---|---|
| `gain` | 触发后得到什么（见下表） |
| `requires` | 触发条件（见下表） |
| `game_effect_tags_any` | 触发所需的卡效果标签，至少命中一个（如 `["good"]`） |
| `fire_limit` | 整个培育最多触发几次（0 = 不限） |
| `fire_interval` | 两次触发之间至少间隔多少个事件（0 = 不限） |

`gain` 键名：

`points` 积分 · `votes` 粉丝投票 · `stamina` 体力 · `Vo` / `Da` / `Vi` 属性 · `upgrade` 强化 ·
`random_upgrade` 随机强化 · `select_upgrade` 选择强化 · `select_delete` 选择删除 ·
`delete` 删除 · `copy` 复制 · `select_copy` 选择复制 · `exchange` 交换 · `additional_skill_choice` 额外选卡 ·
`reward_pool` 奖励池 · `draw` 抽牌 · `param_gain_percent` 属性增益% · `shop_discount_percent` 商店折扣 ·
`next_customize_discount_percent` 下次特別指導折扣 · `next_exam_start` 下场考试开始 · `stars` 星 ·
`random_drink_SR_or_above` / `random_specific_drink` 饮料 · `skill_effect_tag` 技能效果标签 ·
`matching_skills_score_growth` 同名技能得分成长 · `specific_reward_game_key` 指定奖励。

`requires` 键名：

`scenario` 剧本 · `venue` 会场 · `lesson_kind` 课程种类 · `Vo_min` / `Da_min` / `Vi_min` / `Da_max` 属性阈值 ·
`hp_permille_min` 体力千分比 · `points_min` 积分下限 · `draw_plus_discard_count_min` 抽牌+弃牌数量 ·
`exact_base_version` 基础版本一致 · `exact_game_filter_match` 奖励池精确匹配 · `pay_stamina` 支付体力 ·
`interval_known` 触发间隔已知。

## F. `song_rules[].requires_all` — 偶像专属连携的事实开关

| 标识符 | 含义 |
|---|---|
| `ice_window` | 温存时机窗口 |
| `missing_target` | 还缺目标卡 |
| `can_retrieve_from_deck_or_discard` | 能从牌堆 / 弃牌堆检索 |
| `can_enter_full` | 能进全力 |
| `play_in_full` | 全力中可打出 |
| `two_plays_in_full_reachable` | 全力中能打两张 |
| `cumulative_charge_positive` | 累计全力值 > 0 |
| `cumulative_charge_below_10` | 累计全力值 < 10 |
| `threshold_reachable` | 加上这张能到阈值 |
| `missing_switch_source` | 缺强气来源 |
| `target_can_score` | 目标卡能得分 |
| `held_target_usable` | 持有的目标可用 |
| `drive_below_6` / `impression_below_6` | 干劲 / 好印象 < 6 |
| `impression_positive` | 好印象 > 0 |
| `direct_drive_available` / `direct_impression_increase` | 有直接加干劲 / 好印象的来源 |
| `can_play_charge_card` | 能打全力值卡 |
| `has_future_triggers` | 有后续触发 |

## G. 其它

- `song_index` 的键 `SSR` / `SR` / `R` 是卡面稀有度；内部结构是 `偶像 → 曲名 → 推荐分`。
- `p_item_thresholds[]`：`when.resource` ∈ `good` / `focus` / `drive` / `impression` / `charge`，
  `when.min` 是阈值，`outcome` 是达标后的收益（`extra_actions` 或属性增量）。
- `catalog_sha256`：卡表快照校验，卡表变了但规则没重算时，`snapshot_matches` 为假，部分规则自动跳过。

## 移植到 HIF 时的对应关系

流派（`profiles` 的键）和我们的六种 `卡牌流派` 不是一一对应，先按 plan 归类：

| plan | profiles 的键 |
|---|---|
| 感性（`sense`） | `感性·好调`、`感性·集中` |
| 理性（`logic`） | `理性·干劲`、`理性·好印象` |
| 非凡（`anomaly`） | `非凡·强气`、`非凡·全力`、`非凡·温存`、`冰火` |

注意同一英文词在不同流派里含义不同：`guard` 是元気（护盾，另有 `guard_score` 消耗它），
`drive` 是やる気（`理性·干劲` 的引擎），`charge` 是全力値（一个计量槽，不是状态）。
若要用我们 1~5 档的梯队表去套这套权重，粗算是 `{1:78, 2:72, 3:65, 4:55, 5:45}`。
