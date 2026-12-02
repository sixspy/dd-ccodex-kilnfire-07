import { api } from "../api.js";
const { ref, onMounted, defineComponent } = Vue;
export function createStubsBridge() {
  return defineComponent({
    name: "StubsBridge",
    setup() {
      const bridge = ref({ thermo: {}, humidity: {}, blocking: [], seal_ready: false });
      const msg = ref("");
      async function load() {
        bridge.value = await api("/api/stubs/bridge");
      }
      async function setThermo(on) {
        await api("/api/stubs/thermo", { method: "POST", body: { connected: on, last_temp_c: on ? 860 : null } });
        await load();
      }
      async function setHumidity(on) {
        await api("/api/stubs/humidity", { method: "POST", body: { connected: on, rh_pct: on ? 42 : null } });
        await load();
      }
      onMounted(load);
      return { bridge, msg, load, setThermo, setHumidity };
    },
    template: `
    <div class="panel">
      <h3>空桩桥</h3>
      <p class="muted">具名空桩：外置测温仪空桩、窑内湿度空桩。未接通不得用缓存顶替起烧或采温。</p>
      <p :class="bridge.seal_ready ? 'tag-ok' : 'tag-bad'">
        封存齐套：{{ bridge.seal_ready ? '是' : '否（' + bridge.blocking.join('、') + '）' }}
      </p>
      <div class="grid">
        <div class="panel">
          <h4>测温仪空桩</h4>
          <p>接通：<span :class="bridge.thermo.connected ? 'tag-ok' : 'tag-bad'">{{ bridge.thermo.connected ? '是' : '否' }}</span></p>
          <p>读数：{{ bridge.thermo.last_temp_c ?? '—' }}</p>
          <button class="primary" @click="setThermo(true)">接通</button>
          <button class="ghost" @click="setThermo(false)">断开</button>
        </div>
        <div class="panel">
          <h4>湿度空桩</h4>
          <p>接通：<span :class="bridge.humidity.connected ? 'tag-ok' : 'tag-bad'">{{ bridge.humidity.connected ? '是' : '否' }}</span></p>
          <p>湿度：{{ bridge.humidity.rh_pct ?? '—' }}%</p>
          <p>探针序列：<span :class="bridge.humidity.reading_ok ? 'tag-ok' : 'tag-bad'">{{ bridge.humidity.reading_ok ? '可读' : '未通' }}</span></p>
          <p class="tag-bad" v-if="bridge.humidity.error_code">
            湿度探针未通（501）：封存戳分册齐套前禁止盖正式戳
          </p>
          <button class="primary" @click="setHumidity(true)">接通</button>
          <button class="ghost" @click="setHumidity(false)">断开</button>
        </div>
      </div>
    </div>`,
  });
}
