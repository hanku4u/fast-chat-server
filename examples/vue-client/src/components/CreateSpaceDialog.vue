<script setup lang="ts">
// Create a space: a name, who can join, people to invite, and a first room.
import { ref } from "vue";
import ModalDialog from "./ModalDialog.vue";
import UserPicker from "./UserPicker.vue";
import { errorText } from "../lib/session";
import { createSpace, joinedRoom, openSpace } from "../lib/spaces";
import { notify, openRoom } from "../lib/store";

const emit = defineEmits<{ close: [] }>();
const name = ref("");
const topic = ref("");
const isPublic = ref(false);
const firstRoom = ref("general");
const invites = ref<string[]>([]);
const busy = ref(false);
const error = ref("");

async function create(): Promise<void> {
  busy.value = true;
  error.value = "";
  try {
    const { spaceId, roomId } = await createSpace({
      name: name.value.trim(),
      topic: topic.value.trim() || undefined,
      isPublic: isPublic.value,
      invite: invites.value,
      firstRoom: firstRoom.value.trim() || undefined,
    });
    notify(`Created ${name.value.trim()}`);
    // The new rooms arrive with the next sync: open the space, then its first room.
    await joinedRoom(spaceId);
    openSpace(spaceId);
    if (roomId && (await joinedRoom(roomId))) openRoom(roomId);
    emit("close");
  } catch (e) {
    error.value = errorText(e);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <ModalDialog title="Create a space" @close="emit('close')">
    <p class="muted small intro">A space groups rooms for a team or a topic. People you add to the space can join its rooms.</p>
    <form id="create-space" @submit.prevent="create">
      <label for="cs-name">Space name</label>
      <input id="cs-name" v-model="name" required placeholder="e.g. Engineering" style="width: 100%" />
      <label for="cs-topic">Description</label>
      <input id="cs-topic" v-model="topic" placeholder="What is this space for?" style="width: 100%" />
      <fieldset class="access">
        <legend>Who can join</legend>
        <label class="inline"><input v-model="isPublic" type="radio" :value="false" /> Only people who are invited</label>
        <label class="inline"><input v-model="isPublic" type="radio" :value="true" /> Anyone on the server (listed in Explore)</label>
      </fieldset>
      <label for="cs-room">First room</label>
      <div class="row">
        <span class="mono muted">#</span>
        <input id="cs-room" v-model="firstRoom" placeholder="Leave empty for none" style="flex: 1" />
      </div>
      <label>Invite</label>
      <div v-if="invites.length" class="chips">
        <span v-for="u in invites" :key="u" class="chip">
          {{ u }} <button type="button" class="icon" :aria-label="`Remove ${u}`" @click="invites = invites.filter((x) => x !== u)">✕</button>
        </span>
      </div>
      <UserPicker :exclude="invites" :include-agents="false" @pick="(u) => invites.push(u)" />
      <p v-if="error" class="error">{{ error }}</p>
    </form>
    <template #footer>
      <button @click="emit('close')">Cancel</button>
      <button class="primary" type="submit" form="create-space" :disabled="busy || !name.trim()">{{ busy ? "Creating…" : "Create space" }}</button>
    </template>
  </ModalDialog>
</template>

<style scoped>
.intro { margin: 0 0 0.25rem; }
.access { border: none; padding: 0; margin: 0.9rem 0 0; display: flex; flex-direction: column; }
.access legend { font-size: 0.75rem; font-weight: 700; text-transform: uppercase; color: var(--muted); margin-bottom: 0.3rem; padding: 0; }
.chips { display: flex; flex-wrap: wrap; gap: 0.3rem; margin-bottom: 0.4rem; }
.chip { display: inline-flex; align-items: center; background: var(--accent-soft); color: var(--accent-text); border-radius: 4px; padding: 0.1rem 0.1rem 0.1rem 0.5rem; font-size: 0.85rem; }
</style>
