// End-to-end check that matrix-js-sdk (the SDK the Vue frontends use) works
// against fast-chat-server: GitLab SSO login, rooms, invites, messages, typing,
// receipts, profile changes, media, redaction and back-pagination.
//
// Env: FCS_BASE_URL (client base URL), FCS_UI_CALLBACK (allowed SSO redirect URL).

import * as sdk from "matrix-js-sdk";
import { logger } from "matrix-js-sdk/lib/logger.js";

logger.disableAll?.();
logger.setLevel?.("silent");
const BASE_URL = process.env.FCS_BASE_URL ?? "http://127.0.0.1:8008";
const UI_CALLBACK = process.env.FCS_UI_CALLBACK ?? "http://ui.test/callback";

const timeout = setTimeout(() => {
  console.error("e2e: timed out");
  process.exit(1);
}, 90_000);

function step(name) {
  console.log(`e2e: ${name}`);
}

function waitFor(predicate, what, ms = 15_000) {
  return new Promise((resolve, reject) => {
    const started = Date.now();
    const tick = () => {
      let value;
      try {
        value = predicate();
      } catch (e) {
        return reject(e);
      }
      if (value) return resolve(value);
      if (Date.now() - started > ms) return reject(new Error(`timed out waiting for ${what}`));
      setTimeout(tick, 50);
    };
    tick();
  });
}

async function ssoLogin(username) {
  // Exactly what a browser does: the SDK builds the URL, the browser follows redirects.
  const anon = sdk.createClient({ baseUrl: BASE_URL });
  const ssoUrl = anon.getSsoLoginUrl(UI_CALLBACK, "sso", "gitlab");
  let res = await fetch(ssoUrl, { redirect: "manual" });
  if (res.status !== 302) throw new Error(`sso redirect: ${res.status} ${await res.text()}`);
  const authorize = new URL(res.headers.get("location"));
  authorize.searchParams.set("login_hint", username); // the mock GitLab's "sign in as"
  res = await fetch(authorize, { redirect: "manual" });
  res = await fetch(res.headers.get("location"), { redirect: "manual" });
  if (res.status !== 302) throw new Error(`sso callback: ${res.status} ${await res.text()}`);
  const loginToken = new URL(res.headers.get("location")).searchParams.get("loginToken");
  const login = await anon.loginRequest({ type: "m.login.token", token: loginToken });
  return sdk.createClient({
    baseUrl: BASE_URL,
    accessToken: login.access_token,
    userId: login.user_id,
    deviceId: login.device_id,
  });
}

async function start(client) {
  const prepared = new Promise((resolve, reject) => {
    client.on(sdk.ClientEvent.Sync, (state, _prev, data) => {
      if (state === "PREPARED") resolve();
      if (state === "ERROR") reject(data?.error ?? new Error("sync error"));
    });
  });
  await client.startClient({ initialSyncLimit: 20, lazyLoadMembers: false });
  await prepared;
}

function bodies(room) {
  return room
    .getLiveTimeline()
    .getEvents()
    .filter((e) => e.getType() === "m.room.message")
    .map((e) => e.getContent().body);
}

async function main() {
  step("login alice and bob via GitLab SSO");
  const alice = await ssoLogin("alice");
  const bob = await ssoLogin("bob");
  if (alice.getUserId() !== "@alice:" + alice.getDomain()) throw new Error("bad user id");
  await start(alice);
  await start(bob);

  step("alice creates a room and invites bob");
  const { room_id: roomId } = await alice.createRoom({
    name: "E2E room",
    topic: "matrix-js-sdk e2e",
    preset: "private_chat",
    invite: [bob.getUserId()],
  });
  await waitFor(() => bob.getRoom(roomId)?.getMyMembership() === "invite", "bob's invite");

  step("bob joins");
  await bob.joinRoom(roomId);
  await waitFor(
    () => alice.getRoom(roomId)?.getMember(bob.getUserId())?.membership === "join",
    "alice to see bob join",
  );
  if (bob.getRoom(roomId).name !== "E2E room") throw new Error("room name not synced");

  step("messages flow both ways");
  await alice.sendTextMessage(roomId, "hello bob");
  await waitFor(() => bodies(bob.getRoom(roomId)).includes("hello bob"), "bob to get message");
  await bob.sendTextMessage(roomId, "hi alice");
  await waitFor(() => bodies(alice.getRoom(roomId)).includes("hi alice"), "alice to get reply");

  step("typing notifications");
  await bob.sendTyping(roomId, true, 10_000);
  await waitFor(() => alice.getRoom(roomId).getMember(bob.getUserId())?.typing, "typing");
  await bob.sendTyping(roomId, false);

  step("read receipts");
  const last = bob.getRoom(roomId).getLiveTimeline().getEvents().at(-1);
  await bob.sendReadReceipt(last);
  await waitFor(
    () => alice.getRoom(roomId).getUsersReadUpTo(last).includes(bob.getUserId()),
    "alice to see bob's receipt",
  );

  step("display name change propagates");
  await alice.setDisplayName("Alice (E2E)");
  await waitFor(
    () => bob.getRoom(roomId).getMember(alice.getUserId())?.name === "Alice (E2E)",
    "bob to see alice's new name",
  );

  step("media upload and authenticated download");
  const upload = await bob.uploadContent(Buffer.from("hello media"), {
    name: "hello.txt",
    type: "text/plain",
  });
  const url = alice.mxcUrlToHttp(upload.content_uri, undefined, undefined, undefined, false, true, true);
  const media = await fetch(url, { headers: { Authorization: `Bearer ${alice.getAccessToken()}` } });
  if ((await media.text()) !== "hello media") throw new Error("media mismatch");

  step("redaction");
  const { event_id: secretId } = await alice.sendTextMessage(roomId, "secret");
  await waitFor(() => bob.getRoom(roomId).findEventById(secretId), "bob to get secret");
  await alice.redactEvent(roomId, secretId, undefined, { reason: "oops" });
  await waitFor(() => bob.getRoom(roomId).findEventById(secretId)?.isRedacted(), "redaction");

  step("back-pagination from a fresh client");
  for (let i = 0; i < 30; i++) await alice.sendTextMessage(roomId, `bulk ${i}`);
  const carolLike = sdk.createClient({
    baseUrl: BASE_URL,
    accessToken: bob.getAccessToken(),
    userId: bob.getUserId(),
    deviceId: bob.getDeviceId(),
  });
  await start(carolLike);
  const room = carolLike.getRoom(roomId);
  while (room.getLiveTimeline().getPaginationToken(sdk.Direction.Backward)) {
    await carolLike.scrollback(room, 20);
  }
  const all = bodies(room);
  if (!all.includes("hello bob") || !all.includes("bulk 29")) {
    throw new Error(`pagination incomplete: ${all.length} messages`);
  }
  carolLike.stopClient();

  step("leave");
  await bob.leave(roomId);
  await waitFor(
    () => alice.getRoom(roomId)?.getMember(bob.getUserId())?.membership === "leave",
    "alice to see bob leave",
  );

  alice.stopClient();
  bob.stopClient();
  clearTimeout(timeout);
  console.log("e2e: OK");
  // The SDK keeps background timers (e.g. RTC transport polling) alive.
  process.exit(0);
}

main().catch((err) => {
  console.error("e2e: FAILED", err);
  process.exit(1);
});
