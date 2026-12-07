<script setup lang="ts">
// A small menu at a screen position (a right-click, or under a ⋯ button). Closes on
// a click outside, Escape, scrolling or choosing an item.
import { nextTick, onMounted, onUnmounted, ref } from "vue";

export interface MenuItem {
  label: string;
  icon?: string;
  danger?: boolean;
  separator?: boolean; // draw a line above this item
  action: () => void;
}

const props = defineProps<{ x: number; y: number; items: MenuItem[] }>();
const emit = defineEmits<{ close: [] }>();
const el = ref<HTMLElement | null>(null);
const pos = ref({ left: props.x, top: props.y });

function onDocument(e: Event): void {
  if (el.value && e.target instanceof Node && el.value.contains(e.target)) return;
  emit("close");
}
function onKey(e: KeyboardEvent): void {
  if (e.key === "Escape") emit("close");
}

onMounted(async () => {
  await nextTick();
  // Keep the whole menu on screen.
  const r = el.value?.getBoundingClientRect();
  if (r) {
    pos.value = {
      left: Math.max(8, Math.min(props.x, window.innerWidth - r.width - 8)),
      top: Math.max(8, Math.min(props.y, window.innerHeight - r.height - 8)),
    };
  }
  el.value?.querySelector<HTMLElement>("button")?.focus();
  // After a timeout, not now: the right-click that opened the menu is still
  // bubbling and would reach these listeners and close it at once.
  timer = window.setTimeout(() => {
    document.addEventListener("mousedown", onDocument);
    document.addEventListener("contextmenu", onDocument);
    window.addEventListener("resize", onDocument);
  });
  document.addEventListener("keydown", onKey);
});
let timer: number | undefined;
onUnmounted(() => {
  window.clearTimeout(timer);
  document.removeEventListener("mousedown", onDocument);
  document.removeEventListener("contextmenu", onDocument);
  document.removeEventListener("keydown", onKey);
  window.removeEventListener("resize", onDocument);
});

function choose(item: MenuItem): void {
  emit("close");
  item.action();
}
</script>

<template>
  <Teleport to="body">
    <div ref="el" class="menu" role="menu" :style="{ left: `${pos.left}px`, top: `${pos.top}px` }">
      <template v-for="item in items" :key="item.label">
        <div v-if="item.separator" class="separator" />
        <button role="menuitem" :class="{ destructive: item.danger }" @click="choose(item)">
          <span class="label">{{ item.label }}</span>
          <span v-if="item.icon" class="icon-slot">{{ item.icon }}</span>
        </button>
      </template>
    </div>
  </Teleport>
</template>

<style scoped>
.menu {
  position: fixed; z-index: 80; min-width: 12rem; padding: 0.4rem;
  background: var(--elevated); border: 1px solid var(--border); border-radius: 6px; box-shadow: var(--shadow);
}
button {
  display: flex; align-items: center; width: 100%; gap: 0.75rem; text-align: left;
  background: none; border: none; border-radius: 3px; padding: 0.45rem 0.55rem; color: var(--text); font-size: 0.9rem;
}
button:hover:not(:disabled), button:focus-visible { background: var(--accent); color: #fff; outline: none; }
button.destructive { color: var(--danger); }
button.destructive:hover:not(:disabled), button.destructive:focus-visible { background: var(--danger); color: #fff; }
.label { flex: 1; }
.icon-slot { width: 1rem; text-align: center; opacity: 0.8; }
.separator { height: 1px; background: var(--border); margin: 0.3rem 0.25rem; }

/* Phones: taller rows, so each item is a comfortable tap target. */
@media (max-width: 48rem) {
  .menu { min-width: 13rem; max-height: 70vh; max-height: 70dvh; overflow-y: auto; }
  button { padding: 0.7rem 0.6rem; }
}
</style>
