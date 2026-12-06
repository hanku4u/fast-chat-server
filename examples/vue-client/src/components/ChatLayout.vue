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
import { computed } from "vue";
import { me, track } from "../lib/session";
import { currentSpace } from "../lib/spaces";
import { artifactWidth, currentRoom, dialog, dialogRoomId, panel } from "../lib/store";

// A space is never shown as a chat room: its home page stands in for it.
const room = computed(() => (currentRoom.value && !currentRoom.value.isSpaceRoom() ? currentRoom.value : null));

// The room the invite and settings dialogs act on; they close if it goes away.
const dialogRoom = computed(() => {
  track();
  return dialogRoomId.value ? (me().getRoom(dialogRoomId.value) ?? null) : null;
});
</script>

<template>
  <div
    class="layout"
    :class="{ 'with-panel': room && panel !== 'none' }"
    :style="artifactWidth ? { '--artifact-width': `min(${artifactWidth}px, calc(100vw - 72px - 15rem - 20rem))` } : undefined"
  >
    <SpaceRail />
    <SideBar />
    <RoomView v-if="room" :key="room.roomId" :room="room" />
    <SpaceHome v-else-if="currentSpace" :key="currentSpace.roomId" :space="currentSpace" />
    <section v-else class="empty">
      <h2>Welcome</h2>
      <p class="muted">Pick a room on the left, explore public rooms, or start a chat with a colleague or an agent.</p>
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
.layout { display: grid; grid-template-columns: 72px 15rem 1fr; height: 100vh; }
.layout.with-panel { grid-template-columns: 72px 15rem 1fr 16.5rem; }
.layout.with-panel:has(.thread-panel) { grid-template-columns: 72px 15rem 1fr 24rem; }
/* A document gets about half of the room (a split view). */
/* Dragging its edge sets --artifact-width. */
.layout.with-panel:has(.artifact-panel) {
  grid-template-columns: 72px 15rem minmax(20rem, 1fr) var(--artifact-width, minmax(22rem, 1.1fr));
}
.empty { display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 2rem; text-align: center; background: var(--panel); }
@media (max-width: 60rem) {
  .layout.with-panel { grid-template-columns: 72px 13rem 1fr 15rem; }
  .layout.with-panel:has(.artifact-panel) {
    grid-template-columns: 72px 13rem minmax(14rem, 1fr) var(--artifact-width, minmax(16rem, 1fr));
  }
}
.center { justify-content: center; }
</style>
