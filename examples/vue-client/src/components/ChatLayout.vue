<script setup lang="ts">
import CreateRoomDialog from "./CreateRoomDialog.vue";
import ExploreDialog from "./ExploreDialog.vue";
import ProfileDialog from "./ProfileDialog.vue";
import RoomInfo from "./RoomInfo.vue";
import RoomView from "./RoomView.vue";
import SideBar from "./SideBar.vue";
import StartChatDialog from "./StartChatDialog.vue";
import ThreadPanel from "./ThreadPanel.vue";
import { currentRoom, dialog, panel } from "../lib/store";
</script>

<template>
  <div class="layout" :class="{ 'with-panel': currentRoom && panel !== 'none' }">
    <SideBar />
    <RoomView v-if="currentRoom" :key="currentRoom.roomId" :room="currentRoom" />
    <section v-else class="empty">
      <h2>Welcome</h2>
      <p class="muted">Pick a room on the left, explore public rooms, or start a chat with a colleague or an agent.</p>
      <div class="row center">
        <button class="primary" @click="dialog = 'explore'">Explore rooms</button>
        <button @click="dialog = 'create'">Create a room</button>
        <button @click="dialog = 'dm'">Start a chat</button>
      </div>
    </section>
    <RoomInfo v-if="currentRoom && panel === 'info'" :key="`info-${currentRoom.roomId}`" :room="currentRoom" />
    <ThreadPanel v-if="currentRoom && panel === 'thread'" :room="currentRoom" />
  </div>
  <CreateRoomDialog v-if="dialog === 'create'" @close="dialog = null" />
  <ExploreDialog v-if="dialog === 'explore'" @close="dialog = null" />
  <StartChatDialog v-if="dialog === 'dm'" @close="dialog = null" />
  <ProfileDialog v-if="dialog === 'profile'" @close="dialog = null" />
</template>

<style scoped>
.layout { display: grid; grid-template-columns: 17rem 1fr; height: 100vh; }
.layout.with-panel { grid-template-columns: 17rem 1fr 22rem; }
.empty { display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 2rem; text-align: center; }
.center { justify-content: center; }
</style>
