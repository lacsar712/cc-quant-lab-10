# 衡尺盘模拟研究台（cc-quant-lab）

离线量化交易研究产品线，不接真实交易所 API。

## 技术栈

- 后端：Quart + Hypercorn（ASGI）
- 前端：`frontend/` 目录 Vue 3 CDN 单页，Hash 路由，视图模块在 `frontend/js/pages/`
- 端口：**8800**
- 登录：**admin** / **123456**（Cookie：`hengchi_session`）

## 主链

1. 装载品种与 K 线样本  
2. 登记策略参数匣  
3. 跑回测批（权益点入库）  
4. 仿真开平仓  
5. 风控尺拦截超额  
6. 盈亏日结  

## 批边同生（quant-10）

回测批与批次边**同生同灭**，一个写口事务内同时落「回测批次头 / 批次边 / 权益点」：

- **齐套判定只认边表行数**：边表行数 = 批次声明的期望边数才是全边批；队列齐套灯、校验摘要、边表卡片三处数字同数。
- **半批整批回退**：落边中途失败（如切批争用）整批回滚，现行表不留批次头、不留残边，并在返回里写明回退拒因。
- **指纹幂等**：每批带指纹，同一指纹重投一律拒绝，禁止双成、禁止半边回刷。
- **残边沉归档**：回滚前的残边写入 `批次边归档` 审计轨；现行读口只读全边批，缺边批走半边读口，两轨读引用不同、禁止对倒。
- 故障注入：置环境变量 `QUANT_EDGE_FAULT=partial` 可在落边一半时打断写口，用于演练半批回退。

接口：

- `GET /api/backtest/queue`：队列账册（齐套灯、批数、全边边表行、全边/半边分列）
- `GET /api/backtest/half-batches`：半边读口（带拒因）
- `GET /api/backtest/batches/<id>/edges`：边表卡片
- `GET /api/backtest/edges/archived`：归档残边轨
- `GET /api/backtest/edge-audit`：校验服务独立边表核账摘要
- `POST /api/backtest/run`：写口，可带 `fingerprint`

事故夹具：`fixtures/batch_edge_half.json`（12 批、7 全边、5 半边）。

## 本地运行

```bash
cd backend
pip install -r requirements.txt
hypercorn app.main:app --bind 0.0.0.0:8800
```

浏览器打开 http://127.0.0.1:8800/login

## Docker

```bash
docker compose up --build
```

## 测试

```bash
cd backend
pip install -r requirements.txt
pytest ../tests -q
```