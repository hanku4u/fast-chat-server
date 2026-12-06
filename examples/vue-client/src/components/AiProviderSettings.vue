<script setup lang="ts">
// The profile's "AI provider" section: the provider, model and API key that
// agents on people's own providers run on when I ask them.
import { computed, nextTick, onMounted, ref } from "vue";
import { type LlmAccount, type LlmChoice, type LlmProviderKind, llm, PROVIDER_LABELS } from "../lib/fcs";
import { errorText } from "../lib/session";
import { agents, loadAgents, notify } from "../lib/store";

const OTHER = "__other__";

/** Scroll here and focus the form once loaded (opened from an agent's notice). */
const props = defineProps<{ focus?: boolean }>();
const section = ref<HTMLElement | null>(null);

const account = ref<LlmAccount | null>(null);
const provider = ref<LlmProviderKind>("openai");
const baseUrlChoice = ref("");
const customUrl = ref("");
const apiKey = ref("");
const model = ref("");
const models = ref<string[]>([]);
/** Once the models are listed they're a drop-down (a datalist only suggests names
 * matching what's typed: with the first model filled in, it offered just that one);
 * its last option types another name. */
const OTHER_MODEL = "\u0000other";
const typingModel = ref(false);
const modelChoice = computed({
  get: () => (typingModel.value || !models.value.includes(model.value) ? OTHER_MODEL : model.value),
  set: (value: string) => {
    typingModel.value = value === OTHER_MODEL;
    if (!typingModel.value) model.value = value;
  },
});
const busy = ref<"" | "models" | "save" | "remove">("");
const error = ref("");

const saved = computed(() => account.value?.provider ?? null);
const options = computed(() => account.value?.options ?? { providers: [], base_urls: [], custom_base_urls: false });
const neededBy = computed(() => agents.value.filter((a) => a.credentials === "user"));
/** Shown when the server allows providers and some agent needs one (or one is saved). */
const shown = computed(() => !!account.value?.available && (neededBy.value.length > 0 || !!saved.value));
const baseUrl = computed(() =>
  provider.value === "openai" ? undefined : baseUrlChoice.value === OTHER ? customUrl.value.trim() : baseUrlChoice.value,
);
/** The saved key goes with the provider and base URL it was saved for. */
const sameEndpoint = computed(
  () =>
    !!saved.value &&
    saved.value.provider === provider.value &&
    (saved.value.base_url ?? undefined) === baseUrl.value,
);
const keepsSavedKey = computed(() => sameEndpoint.value && !!saved.value?.has_api_key && !apiKey.value.trim());
const keyRequired = computed(() => provider.value === "openai" && !keepsSavedKey.value);
const keyPlaceholder = computed(() => {
  if (sameEndpoint.value && saved.value?.has_api_key) {
    return saved.value.api_key_hint ? `Saved key ending in ${saved.value.api_key_hint}` : "Saved key";
  }
  return provider.value === "openai" ? "sk-…" : "Leave empty if the server needs none";
});
const ready = computed(
  () => !!model.value.trim() && (provider.value === "openai" || !!baseUrl.value) && (!keyRequired.value || !!apiKey.value.trim()),
);

function choice(): LlmChoice {
  const out: LlmChoice = { provider: provider.value };
  if (baseUrl.value) out.base_url = baseUrl.value;
  const key = apiKey.value.trim();
  if (key) out.api_key = key;
  // No key typed: keep the saved one (same endpoint), or none for a self-hosted server.
  else if (!keepsSavedKey.value && provider.value === "openai_compatible") out.api_key = "";
  return out;
}

function fill(): void {
  const s = saved.value;
  const opts = options.value;
  provider.value = s?.provider ?? opts.providers[0] ?? "openai";
  if (s?.base_url && opts.base_urls.includes(s.base_url)) baseUrlChoice.value = s.base_url;
  else if (s?.base_url) {
    baseUrlChoice.value = OTHER;
    customUrl.value = s.base_url;
  } else baseUrlChoice.value = opts.base_urls[0] ?? (opts.custom_base_urls ? OTHER : "");
  model.value = s?.model ?? "";
  apiKey.value = "";
  models.value = [];
}

async function load(): Promise<void> {
  try {
    account.value = await llm.get();
    fill();
  } catch (e) {
    error.value = errorText(e);
  }
}
onMounted(async () => {
  await load();
  if (props.focus && shown.value) {
    await nextTick();
    section.value?.scrollIntoView({ block: "start" });
    section.value?.querySelector<HTMLElement>(saved.value ? "#ai-key" : "#ai-provider-kind")?.focus();
  }
});

async function loadModels(): Promise<void> {
  busy.value = "models";
  error.value = "";
  try {
    models.value = (await llm.models(choice())).models;
    typingModel.value = false;
    if (!models.value.length) error.value = "The provider didn't list any models: type the model's name.";
    else if (!model.value || !models.value.includes(model.value)) model.value = models.value[0];
  } catch (e) {
    error.value = errorText(e);
  } finally {
    busy.value = "";
  }
}

async function save(): Promise<void> {
  busy.value = "save";
  error.value = "";
  try {
    await llm.save({ ...choice(), model: model.value.trim() });
    notify("AI provider saved");
    await Promise.all([load(), loadAgents()]);
  } catch (e) {
    error.value = errorText(e);
  } finally {
    busy.value = "";
  }
}

async function remove(): Promise<void> {
  if (!confirm("Remove your AI provider and its key? Agents that run on it stop answering you.")) return;
  busy.value = "remove";
  try {
    await llm.remove();
    notify("AI provider removed");
    await Promise.all([load(), loadAgents()]);
  } catch (e) {
    error.value = errorText(e);
  } finally {
    busy.value = "";
  }
}

function host(url: string | null): string {
  if (!url) return "OpenAI";
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

const tokens = (n: number) => n.toLocaleString();
</script>

<template>
  <section v-if="shown" id="ai-provider" ref="section" class="ai">
    <h3>AI provider</h3>
    <p class="small muted">
      <template v-if="neededBy.length">{{ neededBy.map((a) => a.display_name).join(", ") }} {{ neededBy.length === 1 ? "runs" : "run" }}</template>
      <template v-else>Some agents run</template>
      on your own AI provider, so their answers to you use your account and model. Your key is stored encrypted and is never shown again.
    </p>

    <div v-if="saved" class="status small" :class="{ warn: !saved.usable }">
      <template v-if="saved.usable">
        ✓ Agents answer you with <b>{{ saved.model }}</b> on {{ host(saved.base_url) }}<template v-if="saved.api_key_hint">, key ending in {{ saved.api_key_hint }}</template>.
      </template>
      <template v-else>Your saved settings can't be used any more (the server's settings changed). Enter your key again and save.</template>
      <div v-if="account?.usage.runs" class="muted">
        Last {{ account.usage.days }} days: {{ account.usage.runs }} {{ account.usage.runs === 1 ? "answer" : "answers" }},
        {{ tokens(account.usage.input_tokens) }} tokens in, {{ tokens(account.usage.output_tokens) }} out.
      </div>
    </div>

    <form class="form" @submit.prevent="save">
      <label for="ai-provider-kind">Provider</label>
      <select id="ai-provider-kind" v-model="provider" @change="models = []">
        <option v-for="p in options.providers" :key="p" :value="p">{{ PROVIDER_LABELS[p] }}</option>
      </select>

      <template v-if="provider === 'openai_compatible'">
        <label for="ai-base-url">Server</label>
        <select v-if="options.base_urls.length" id="ai-base-url" v-model="baseUrlChoice" @change="models = []">
          <option v-for="u in options.base_urls" :key="u" :value="u">{{ u }}</option>
          <option v-if="options.custom_base_urls" :value="OTHER">Another server…</option>
        </select>
        <input
          v-if="baseUrlChoice === OTHER || !options.base_urls.length"
          :id="options.base_urls.length ? 'ai-custom-url' : 'ai-base-url'"
          v-model="customUrl"
          type="url"
          placeholder="https://llm.example.com/v1"
          aria-label="Server base URL"
          @focus="baseUrlChoice = OTHER"
        />
      </template>

      <label for="ai-key">API key<template v-if="provider === 'openai_compatible'"> (optional)</template></label>
      <input id="ai-key" v-model="apiKey" type="password" autocomplete="off" spellcheck="false" :placeholder="keyPlaceholder" />

      <label for="ai-model">Model</label>
      <div class="row model">
        <select v-if="models.length" id="ai-model" v-model="modelChoice">
          <option v-for="m in models" :key="m" :value="m">{{ m }}</option>
          <option :value="OTHER_MODEL">Another model (type its name)…</option>
        </select>
        <input
          v-if="!models.length || modelChoice === OTHER_MODEL"
          :id="models.length ? 'ai-model-name' : 'ai-model'"
          v-model="model"
          :aria-label="models.length ? 'Model name' : undefined"
          autocomplete="off"
          spellcheck="false"
          placeholder="e.g. gpt-5-mini or llama3"
        />
        <button type="button" :disabled="!!busy || (keyRequired && !apiKey.trim()) || (provider !== 'openai' && !baseUrl)" @click="loadModels">
          {{ busy === "models" ? "Checking…" : "Check and list models" }}
        </button>
      </div>
      <p v-if="models.length" class="small muted">Connected: {{ models.length }} {{ models.length === 1 ? "model" : "models" }} available.</p>

      <p v-if="error" class="error small" role="alert">{{ error }}</p>
      <div class="row actions">
        <button class="primary" :disabled="!!busy || !ready">{{ busy === "save" ? "Saving…" : "Save AI provider" }}</button>
        <button v-if="saved" type="button" class="danger" :disabled="!!busy" @click="remove">Remove</button>
      </div>
    </form>
  </section>
</template>

<style scoped>
h3 { font-size: 0.75rem; text-transform: uppercase; color: var(--muted); margin: 1.5rem 0 0.5rem; }
.status { background: var(--panel-alt); border-radius: 6px; padding: 0.5rem 0.7rem; margin-bottom: 0.75rem; }
.status.warn { background: var(--warn-soft); }
.form select, .form input { width: 100%; margin-bottom: 0.6rem; }
.model { gap: 0.5rem; margin-bottom: 0.4rem; }
.model input, .model select { flex: 1; min-width: 0; margin-bottom: 0; }
.model button { white-space: nowrap; }
.actions { gap: 0.5rem; margin-top: 0.25rem; }
</style>
