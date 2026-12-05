<script setup lang="ts">
import { ref } from "vue";
import ModalDialog from "./ModalDialog.vue";
import UserPicker from "./UserPicker.vue";
import { errorText } from "../lib/session";
import { directChat, openRoom } from "../lib/store";

const emit = defineEmits<{ close: [] }>();
const error = ref("");
const busy = ref(false);

async function start(userId: string): Promise<void> {
  busy.value = true;
  error.value = "";
  try {
    openRoom(await directChat(userId));
    emit("close");
  } catch (e) {
    error.value = errorText(e);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <ModalDialog title="Start a chat" @close="emit('close')">
    <p class="small muted">Find a colleague or an agent. For someone on another department's server, enter their full ID.</p>
    <UserPicker @pick="start" />
    <p v-if="busy" class="muted">Starting…</p>
    <p v-if="error" class="error">{{ error }}</p>
  </ModalDialog>
</template>
