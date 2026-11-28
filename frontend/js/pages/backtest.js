import { api } from "../api.js";
import { drawEquityLine, fmtNum } from "../chart.js";

export const BacktestPanel = {
  name: "BacktestPanel",
  props: { symbolId: Number, strategyId: Number },
  emits: ["toast"],
  data() {
    return {
      batches: [],
      halfBatches: [],
      archived: [],
      audit: {},
      ledger: {},
      equity: [],
      edgeCard: [],
      edgeCardBatch: null,
      capital: 1000000,
      loading: false,
      selectedBatch: null,
    };
  },
  async mounted() {
    await this.reload();
  },
  template: `
  <section>
    <h2>回测批 · 批边同生</h2>
    <div class="sim-bar">
      <label>起始资金<input class="num" type="number" v-model.number="capital" /></label>
      <button :disabled="loading || !symbolId || !strategyId" @click="run">运行回测批</button>
      <span v-if="!symbolId || !strategyId">请先在研究台选择品种与策略</span>
    </div>

    <h3 style="margin-top:1rem">队列齐套账册</h3>
    <table class="data-table" style="margin-top:0.5rem">
      <thead>
        <tr><th>总批数</th><th>全边批</th><th>半边批</th><th>全边边表行</th><th>归档残边</th><th>齐套灯</th></tr>
      </thead>
      <tbody>
        <tr>
          <td class="num">{{ ledger.total_batches ?? 0 }}</td>
          <td class="num">{{ ledger.complete_batches ?? 0 }}</td>
          <td class="num">{{ ledger.half_batches ?? 0 }}</td>
          <td class="num">{{ ledger.complete_edge_rows ?? 0 }}</td>
          <td class="num">{{ ledger.archived_edge_rows ?? 0 }}</td>
          <td>
            <span :class="ledger.齐套灯 ? 'edge-ok' : 'edge-bad'">
              {{ ledger.齐套灯 ? "齐套" : "缺边·红" }}
            </span>
          </td>
        </tr>
      </tbody>
    </table>
    <p v-if="audit.half_batch_codes && audit.half_batch_codes.length" class="edge-bad" style="margin:0.4rem 0">
      校验摘要判红：缺边批 {{ audit.half_batch_codes.join("、") }}
    </p>

    <h3>全边批（现行读口）</h3>
    <table class="data-table" style="margin-top:0.5rem">
      <thead>
        <tr><th>批次号</th><th>策略</th><th>品种</th><th>边数/期望</th><th>齐套</th><th>起始</th><th>结束</th><th>胜率</th><th>回撤</th><th></th></tr>
      </thead>
      <tbody>
        <tr v-for="b in batches" :key="b.id">
          <td class="num">{{ b.批次号 }}</td>
          <td>{{ b.策略名 }}</td>
          <td>{{ b.品种代码 }}</td>
          <td class="num">{{ b.边数 }}/{{ b.期望边数 }}</td>
          <td><span :class="b.齐套 ? 'edge-ok' : 'edge-bad'">{{ b.齐套 ? "齐" : "缺" }}</span></td>
          <td class="num">{{ fmt(b.起始资金) }}</td>
          <td class="num">{{ fmt(b.结束资金) }}</td>
          <td class="num">{{ pct(b.胜率) }}</td>
          <td class="num">{{ pct(b.最大回撤) }}</td>
          <td>
            <button @click="loadCurve(b.id)">曲线</button>
            <button @click="loadEdges(b)">边表</button>
          </td>
        </tr>
        <tr v-if="!batches.length"><td colspan="10">暂无全边批</td></tr>
      </tbody>
    </table>

    <h3>半边批（缺边读口 · 整批回退）</h3>
    <table class="data-table" style="margin-top:0.5rem">
      <thead>
        <tr><th>批次号</th><th>指纹</th><th>边数/期望</th><th>缺口</th><th>回退拒因</th></tr>
      </thead>
      <tbody>
        <tr v-for="b in halfBatches" :key="b.id">
          <td class="num">{{ b.批次号 }}</td>
          <td class="num">{{ b.指纹 }}</td>
          <td class="num">{{ b.边数 }}/{{ b.期望边数 }}</td>
          <td class="num edge-bad">{{ b.期望边数 - b.边数 }}</td>
          <td>{{ b.拒因 || "半批整批回退" }}</td>
        </tr>
        <tr v-if="!halfBatches.length"><td colspan="5">无半边批，队列齐套</td></tr>
      </tbody>
    </table>

    <h3 v-if="edgeCard.length">边表卡片 · {{ edgeCardBatch }}</h3>
    <table v-if="edgeCard.length" class="data-table" style="margin-top:0.5rem">
      <thead><tr><th>序号</th><th>边码</th><th>指纹</th><th>写入时刻</th></tr></thead>
      <tbody>
        <tr v-for="e in edgeCard" :key="e.id">
          <td class="num">{{ e.序号 }}</td>
          <td class="num">{{ e.边码 }}</td>
          <td class="num">{{ e.指纹 }}</td>
          <td>{{ e.写入时刻 }}</td>
        </tr>
      </tbody>
    </table>

    <h3>归档残边轨（只读审计）</h3>
    <table class="data-table" style="margin-top:0.5rem">
      <thead><tr><th>批次号</th><th>序号</th><th>边码</th><th>指纹</th><th>拒因</th><th>归档时刻</th></tr></thead>
      <tbody>
        <tr v-for="a in archived" :key="a.id">
          <td class="num">{{ a.批次号 }}</td>
          <td class="num">{{ a.序号 }}</td>
          <td class="num">{{ a.边码 }}</td>
          <td class="num">{{ a.指纹 }}</td>
          <td>{{ a.拒因 }}</td>
          <td>{{ a.归档时刻 }}</td>
        </tr>
        <tr v-if="!archived.length"><td colspan="6">无归档残边</td></tr>
      </tbody>
    </table>

    <div class="chart-box" ref="eqBox" style="min-height:220px;margin-top:0.75rem"></div>
  </section>
  `,
  methods: {
    fmt: fmtNum,
    pct(v) {
      if (v === null || v === undefined) return "—";
      return (Number(v) * 100).toFixed(2) + "%";
    },
    async reload() {
      const [queue, audit, arc] = await Promise.all([
        api.batchQueue(),
        api.edgeAudit(),
        api.archivedEdges(),
      ]);
      this.ledger = queue;
      this.batches = queue.items || [];
      this.halfBatches = queue.half_items || [];
      this.audit = audit;
      this.archived = arc.items || [];
    },
    async run() {
      this.loading = true;
      try {
        const res = await api.runBacktest({
          strategy_id: this.strategyId,
          symbol_id: this.symbolId,
          capital: this.capital,
          fingerprint: "fp-ui-" + Date.now(),
        });
        this.$emit("toast", `批次 ${res.batch_code} 齐套，边数 ${res.expected_edges}，终值 ${fmtNum(res.end_capital)}`);
        await this.reload();
        await this.loadCurve(res.batch_id);
      } catch (e) {
        this.$emit("toast", e.message);
        await this.reload();
      } finally {
        this.loading = false;
      }
    },
    async loadCurve(id) {
      this.selectedBatch = id;
      const data = await api.batchEquity(id);
      this.equity = data.points || [];
      drawEquityLine(this.$refs.eqBox, this.equity, 720, 220);
    },
    async loadEdges(b) {
      this.edgeCardBatch = b.批次号;
      const data = await api.batchEdges(b.id);
      this.edgeCard = data.items || [];
    },
  },
};
