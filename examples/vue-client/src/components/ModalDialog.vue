<script setup lang="ts">
defineProps<{ title: string; wide?: boolean }>();
const emit = defineEmits<{ close: [] }>();
</script>

<template>
  <div class="backdrop" @mousedown.self="emit('close')" @keydown.esc="emit('close')">
    <div class="modal" :class="{ wide }" role="dialog" :aria-label="title">
      <header class="row">
        <h2>{{ title }}</h2>
        <span class="spacer" />
        <button class="icon" aria-label="Close" @click="emit('close')">✕</button>
      </header>
      <div class="content"><slot /></div>
      <footer v-if="$slots.footer" class="row"><span class="spacer" /><slot name="footer" /></footer>
    </div>
  </div>
</template>

<style scoped>
.backdrop {
  position: fixed; inset: 0; background: rgba(20, 24, 32, 0.45);
  display: flex; align-items: flex-start; justify-content: center; padding-top: 8vh; z-index: 50;
}
.modal {
  background: var(--panel); border-radius: 12px; width: min(30rem, 94vw); max-height: 84vh;
  display: flex; flex-direction: column; box-shadow: 0 20px 50px rgba(0, 0, 0, 0.25);
}
.modal.wide { width: min(44rem, 94vw); }
header { padding: 0.9rem 1.1rem 0.4rem; }
h2 { margin: 0; font-size: 1.1rem; }
.content { padding: 0 1.1rem 1rem; overflow-y: auto; }
footer { padding: 0.75rem 1.1rem; border-top: 1px solid var(--border); }
</style>
