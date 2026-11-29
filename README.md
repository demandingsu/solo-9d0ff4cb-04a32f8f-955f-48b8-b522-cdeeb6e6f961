# 广播剧联排场记口令 API

联排时演员会跳词，场记仍要把到点的音效口令按顺序交给音效师核对。
这个 FastAPI 服务负责：录入分场剧本、记下听清的台词、推算所有可能的
剧本位置、判断哪些口令已经"到点"，并保证一次只交付一条、按编号确认。

联排前音效师还要拿到整场的**播放通道表**：每条口令从所挂的台词行起播，
音效师填之后的收声行（或选散场），服务在 1～4 路通道里排齐所有口令并
保存成整张表。

## 启动

```bash
docker compose up --build
```

打开 <http://localhost:8000/docs> 即可在 Swagger UI 里逐项演示。

数据存放在 Docker 卷 `cue-data`（容器内 `/app/data/scene_cues.db`），
`docker compose down` 不会丢；要清空请加 `-v`。

本地不用 Docker 也可以：

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

## 演示步骤（在 /docs 里按顺序点）

1. `POST /scenes` 用默认示例创建一场：四句台词、两条口令
   （"雨声渐强"挂第 2 句后，"雷声"挂第 4 句后），`max_skip = 1`。
2. `POST /scenes/{scene_id}/notes` 记 `林 / 灯还没灭。` → 可能位置 `[0]`，
   `pending_cue` 仍为 `null`。
3. 再记 `周 / 那就再等等。` → 口令 1 到点，`GET .../cues/pending` 返回它。
4. 不确认，继续记 `林 / 我听见脚步声了。` 和 `周 / 别回头。`
   → 两条口令都到点，但 pending 仍只给口令 1；`due_unconfirmed_count = 2`。
5. 用 `{"cue_no": 2}` 确认 → 409；用 `{"cue_no": 1}` 确认 → 成功后
   pending 立刻变成口令 2，跨过的口令按序补齐。
6. 记一句剧本里没有的台词 → 422，场次可能位置与口令游标都不变。

## 排播放通道表（联排前）

在 `/docs` 的 **播放通道** 分组里：

1. `POST /scenes/{id}/schedule` 提交本场 `channel_count`（1～4）和**每条**
   口令的排布：`stop_line`（收声行）或 `stop_at_scene_end: true`，
   已接好线的口令可填 `fixed_channel`。

   ```json
   {
     "channel_count": 2,
     "cues": [
       {"cue_no": 1, "stop_line": 2, "fixed_channel": 1},
       {"cue_no": 2, "stop_at_scene_end": true}
     ]
   }
   ```

2. 排成返回 201 和整张新表（`version` 递增），并成为当前表。
3. `GET /scenes/{id}/schedule` 查当前表；
   `GET .../schedule/versions`（新到旧）和 `.../versions/{version}`
   查历史表。
4. 排不下返回 422，`detail.message` 说明原因（最拥挤的行、同时播放的
   口令、固定通道冲突等），`schedule_saved: false`，上一张表保持可查。

规则细节：

* **区间**：口令从所挂台词行（`start_line`）起播，到 `stop_line` 之前收声，
  按半开区间 `[start, stop)` 计算；`stop_line == 剧本行数` 表示播到散场。
  收声行必须大于起播行，最大可填到剧本行数（= 散场）。
* **交接**：上一条的收声行可以就是下一条的起播行——同一行先收声、
  再起播，两段声音不重叠，因此可以共用一路。
* **一路一条**：同一路通道上任意两条口令的区间不能重叠；峰值同时播放的
  口令数不能超过 `channel_count`。
* **固定通道**：`fixed_channel` 的口令只能落在那一路；接线之间互相冲突、
  或超出本场通道数会明确报错。
* **换通道最少**：已有上一张表时，在所有可行排法里优先选"需要换通道的
  口令数最少"的一张（通道号变了就算换）；并列时用通道号之和稳定取号。
  响应里 `changed_cue_nos` / 每条口令的 `previous_channel`、`changed`
  会标出谁换了通道。
* **整表保存**：每次排成保存整张快照（含当次收声行设置），旧版本不覆盖。

## 规则实现

* **口令编号**：按剧本行序自动编号（从 1 开始），也挂在具体行之后
  （`line_index`）。
* **听记衔接**：从"开场"（位置 `-1`）或上一笔的**所有**可能位置往后找
  能接上的行。角色名和原词（规范化空白与全半角后）都必须一致；相邻两笔
  之间漏听的句数（`j - i - 1`，开场为 `j`）不得超过 `max_skip`。
  重复台词会保留为多个可能位置。
* **到点**：所有可能位置都到达或越过口令所在行，即
  `min(possible_positions) >= cue.line_index`。
* **一次一条**：`GET /cues/pending` 只返回最早到点且未确认的一条；
  `POST /cues/confirm` 必须带当前编号，编号不符、未到点或已全部确认
  返回 409，状态不变。
* **等确认时继续记**：听记接口不要求先确认口令；期间跨过的口令会在
  之后按编号顺序逐条交付。
* **退回**：听记对不上任何可能位置返回 422，可能位置、听记列表和口令
  游标都不变。

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/scenes` | 录入一场：`title`、`max_skip`、`lines[{character,text,cue?}]` |
| GET | `/scenes` | 场次列表与进度摘要 |
| GET | `/scenes/{id}` | 详情：剧本、可能位置、听记、待确认口令 |
| DELETE | `/scenes/{id}` | 删除场次及其听记 |
| POST | `/scenes/{id}/notes` | 记一句听清的台词 |
| GET | `/scenes/{id}/cues` | 按剧本顺序列出全部口令 |
| GET | `/scenes/{id}/cues/pending` | 当前唯一可交付的口令 |
| POST | `/scenes/{id}/cues/confirm` | 凭 `cue_no` 确认当前口令 |
| POST | `/scenes/{id}/schedule` | 排整场播放通道表并保存为新版本 |
| GET | `/scenes/{id}/schedule` | 当前播放通道表 |
| GET | `/scenes/{id}/schedule/versions` | 历史通道表（新到旧） |
| GET | `/scenes/{id}/schedule/versions/{version}` | 指定版本的通道表 |
| GET | `/healthz` | 健康检查 |

## 测试

```bash
pip install -r requirements-dev.txt
pytest
```

真实服务走查（服务已启动时）：

```bash
python scripts/demo_walkthrough.py http://127.0.0.1:8000
```

走查脚本也会排通道表：首排、改收声点后的重排（核对只换了必要的通道）、
一路通道排不下的 422 说明，以及失败后上一张表仍在、历史版本仍可查。
