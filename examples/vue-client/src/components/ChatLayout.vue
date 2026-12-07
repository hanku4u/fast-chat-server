<script setup lang="ts">
import CreateRoomDialog from "./CreateRoomDialog.vue";
import CreateSpaceDialog from "./CreateSpaceDialog.vue";
import ExploreDialog from "./ExploreDialog.vue";
import InviteDialog from "./InviteDialog.vue";
import ProfileDialog from "./ProfileDialog.vue";
import RoomInfo from "./RoomInfo.vue";
import RoomSettingsDialog from "./RoomSettingsDialog.vue";
import RoomView from "./RoomView.vue";
import SideBar from "./SideBar.vue";
import SpaceHome from "./SpaceHome.vue";
import SpaceRail from "./SpaceRail.vue";
import StartChatDialog from "./StartChatDialog.vue";
import ArtifactPanel from "./ArtifactPanel.vue";
import ThreadPanel from "./ThreadPanel.vue";
import { computed, onMounted, onUnmounted, watch } from "vue";
import { me, track } from "../lib/session";
import { currentSpace, currentSpaceId } from "../lib/spaces";
import { artifactWidth, closeNav, currentRoom, currentRoomId, dialog, dialogRoomId, navOpen, panel, toggleNav, view } from "../lib/store";

// A space is never shown as a chat room: its home page stands in for it.
const room = computed(() => (currentRoom.value && !currentRoom.value.isSpaceRoom() ? currentRoom.value : null));

// The room the invite and settings dialogs act on; they close if it goes away.
const dialogRoom = computed(() => {
  track();
  return dialogRoomId.value ? (me().getRoom(dialogRoomId.value) ?? null) : null;
});

// The room list is a drawer on a phone. Anything it opens puts it away, so the
// drawer never hides the thing that was just picked.
watch([currentRoomId, currentSpaceId, view, dialog], () => closeNav());

function onKey(e: KeyboardEvent): void {
  if (e.key === "Escape" && navOpen.value) closeNav();
}
onMounted(() => document.addEventListener("keydown", onKey));
onUnmounted(() => document.removeEventListener("keydown", onKey));
</script>

<template>
  <div
    class="layout"
    :class="{ 'with-panel': room && panel !== 'none', 'nav-open': navOpen }"
    :style="artifactWidth ? { '--artifact-width': `min(${artifactWidth}px, calc(100vw - 72px - 15rem - 20rem))` } : undefined"
  >
    <SpaceRail />
    <SideBar />
    <!-- Only interactive on a phone, where it closes the room list. -->
    <div class="nav-scrim" aria-hidden="true" @click="closeNav" />
    <!-- With no room open there is no room header to hold the room-list button
         (a space's home page has its own, in its header). -->
    <button
      v-if="!room && !currentSpace"
      class="icon nav-fab"
      aria-label="Open room list"
      aria-controls="room-list"
      :aria-expanded="navOpen"
      @click="toggleNav"
    >
      <span aria-hidden="true">☰</span>
    </button>
    <RoomView v-if="room" :key="room.roomId" :room="room" />
    <SpaceHome v-else-if="currentSpace" :key="currentSpace.roomId" :space="currentSpace" />
    <section v-else class="empty">
      <h2>Welcome</h2>
      <p class="muted">Pick a room from the room list, explore public rooms, or start a chat with a colleague or an agent.</p>
      <div class="row center">
        <button class="primary" @click="dialog = 'explore'">Explore rooms</button>
        <button @click="dialog = 'createSpace'">Create a space</button>
        <button @click="dialog = 'create'">Create a room</button>
        <button @click="dialog = 'dm'">Start a chat</button>
      </div>
    </section>
    <RoomInfo v-if="room && panel === 'info'" :key="`info-${room.roomId}`" :room="room" />
    <ThreadPanel v-if="room && panel === 'thread'" :room="room" />
    <ArtifactPanel v-if="room && panel === 'artifact'" :key="`artifact-${room.roomId}`" :room="room" />
  </div>
  <CreateRoomDialog v-if="dialog === 'create'" @close="dialog = null" />
  <CreateSpaceDialog v-if="dialog === 'createSpace'" @close="dialog = null" />
  <ExploreDialog v-if="dialog === 'explore'" @close="dialog = null" />
  <StartChatDialog v-if="dialog === 'dm'" @close="dialog = null" />
  <ProfileDialog v-if="dialog === 'profile'" @close="dialog = null" />
  <InviteDialog v-if="dialog === 'invite' && dialogRoom" :key="`invite-${dialogRoom.roomId}`" :room="dialogRoom" @close="dialog = null" />
  <RoomSettingsDialog v-if="dialog === 'settings' && dialogRoom" :key="`settings-${dialogRoom.roomId}`" :room="dialogRoom" @close="dialog = null" />
</template>

<style scoped>
.layout { display: grid; grid-template-columns: 72px 15rem 1fr; height: 100vh; height: 100dvh; }
.layout.with-panel { grid-template-columns: 72px 15rem 1fr 16.5rem; }
.layout.with-panel:has(.thread-panel) { grid-template-columns: 72px 15rem 1fr 24rem; }
/* A document gets about half of the room (a split view). */
/* Dragging its edge sets --artifact-width. */
.layout.with-panel:has(.artifact-panel) {
  grid-template-columns: 72px 15rem minmax(20rem, 1fr) var(--artifact-width, minmax(22rem, 1.1fr));
}
.empty { display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 2rem; text-align: center; background: var(--panel); }
.nav-scrim { display: none; }
.nav-fab { display: none; }
@media (max-width: 60rem) {
  .layout.with-panel { grid-template-columns: 72px 13rem 1fr 15rem; }
  .layout.with-panel:has(.artifact-panel) {
    grid-template-columns: 72px 13rem minmax(14rem, 1fr) var(--artifact-width, minmax(16rem, 1fr));
  }
}
.center { justify-content: center; }

/* Phones: one column, the space bar across the top, and the room list as a
   drawer over the conversation. Panels become full-screen sheets of their own. */
@media (max-width: 48rem) {
  .layout,
  .layout.with-panel,
  .layout.with-panel:has(.thread-panel),
  .layout.with-panel:has(.artifact-panel) {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: 56px minmax(0, 1fr);
    height: 100vh;
    height: 100dvh;
    overflow: hidden;
  }
  .sidebar {
    position: fixed;
    top: 56px;
    bottom: 0;
    left: 0;
    width: min(86vw, 20rem);
    z-index: 40;
    transform: translateX(-100%);
    visibility: hidden;
    transition: transform 0.18s ease, visibility 0.18s;
    box-shadow: var(--shadow);
  }
  .layout.nav-open .sidebar { transform: none; visibility: visible; }
  .nav-scrim { display: none; position: fixed; inset: 56px 0 0; background: var(--backdrop); z-index: 35; }
  .layout.nav-open .nav-scrim { display: block; }
  .nav-fab {
    display: inline-flex;
    position: fixed;
    top: calc(56px + 0.5rem);
    left: 0.5rem;
    z-index: 20;
    font-size: 1.15rem;
    padding: 0.4rem 0.5rem;
    background: var(--panel-alt);
    border-color: var(--border);
  }
  .empty { padding: 1.25rem; }
}
</style>
