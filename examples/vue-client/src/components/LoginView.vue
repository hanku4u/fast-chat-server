<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { type ServerInfo, serverInfo } from "../lib/fcs";
import { config, devLogin, errorText, passwordLogin, registerAccount, startLogin, usernameProblem } from "../lib/session";

const props = defineProps<{ error?: string }>();
const info = ref<ServerInfo | null>(null);
onMounted(async () => (info.value = await serverInfo()));

const mode = ref<"signin" | "register">("signin");
const username = ref("");
const password = ref("");
const confirmPassword = ref("");
const busy = ref<"" | "password" | "dev">("");
const formError = ref("");
const nameError = ref("");

const sso = computed(() => info.value?.sso.enabled !== false);
const passwords = computed(() => !!info.value?.password_login);
const canRegister = computed(() => passwords.value && info.value?.registration === "open");
const minLength = computed(() => info.value?.password_min_length ?? 8);
const registering = computed(() => mode.value === "register" && canRegister.value);

const intro = computed(() => {
  if (registering.value) return "Create an account";
  if (passwords.value && sso.value) return "Sign in with your user name and password, or with GitLab";
  if (passwords.value) return "Sign in with your user name and password";
  if (sso.value) return "Sign in with your GitLab account to chat with your department";
  return "Chat";
});

function switchMode(to: "signin" | "register"): void {
  mode.value = to;
  formError.value = nameError.value = "";
  password.value = confirmPassword.value = "";
}

async function checkName(): Promise<void> {
  nameError.value = registering.value && username.value.trim() ? ((await usernameProblem(username.value.trim())) ?? "") : "";
}

async function submit(): Promise<void> {
  formError.value = "";
  const name = username.value.trim();
  if (registering.value) {
    if (password.value.length < minLength.value) {
      formError.value = `The password must be at least ${minLength.value} characters.`;
      return;
    }
    if (password.value !== confirmPassword.value) {
      formError.value = "The passwords don't match.";
      return;
    }
  }
  busy.value = "password";
  try {
    if (registering.value) await registerAccount(name, password.value);
    else await passwordLogin(name, password.value);
  } catch (e) {
    formError.value = errorText(e);
    busy.value = "";
  }
}

async function continueAsTemporaryUser(): Promise<void> {
  busy.value = "dev";
  formError.value = "";
  try {
    await devLogin();
  } catch (e) {
    formError.value = `Couldn't sign in: ${errorText(e)}`;
    busy.value = "";
  }
}
</script>

<template>
  <div class="login">
    <div class="card">
      <div class="logo">💬</div>
      <h1>{{ config.brand }}</h1>
      <p class="muted">
        {{ intro }}<template v-if="info && !registering"> on <b>{{ info.server_name }}</b></template>.
      </p>
      <p v-if="props.error || formError" class="error" role="alert">{{ formError || props.error }}</p>

      <form v-if="passwords" class="password-form" @submit.prevent="submit">
        <label for="login-user">User name</label>
        <input
          id="login-user"
          v-model="username"
          autocomplete="username"
          autocapitalize="none"
          spellcheck="false"
          required
          @blur="checkName"
        />
        <p v-if="registering && nameError" class="small error">{{ nameError }}</p>
        <p v-else-if="registering" class="small muted hint">
          Your ID will be <span class="mono">@{{ username.trim().toLowerCase() || "name" }}:{{ info?.server_name }}</span>
        </p>
        <label for="login-password">Password</label>
        <input
          id="login-password"
          v-model="password"
          type="password"
          :autocomplete="registering ? 'new-password' : 'current-password'"
          required
        />
        <template v-if="registering">
          <label for="login-confirm">Confirm password</label>
          <input id="login-confirm" v-model="confirmPassword" type="password" autocomplete="new-password" required />
          <p class="small muted hint">At least {{ minLength }} characters.</p>
        </template>
        <button class="primary big" :disabled="!!busy || !username.trim() || !password">
          <template v-if="busy === 'password'">{{ registering ? "Creating account…" : "Signing in…" }}</template>
          <template v-else>{{ registering ? "Create account" : "Sign in" }}</template>
        </button>
        <p v-if="canRegister" class="small switch">
          <template v-if="registering">Already have an account? <button type="button" class="link" @click="switchMode('signin')">Sign in</button></template>
          <template v-else>New here? <button type="button" class="link" @click="switchMode('register')">Create an account</button></template>
        </p>
      </form>

      <template v-if="sso && !registering">
        <div v-if="passwords" class="divider small muted"><span>or</span></div>
        <button :class="passwords ? 'big' : 'primary big'" @click="startLogin">Sign in with GitLab</button>
      </template>

      <div v-if="info?.dev_login && !registering" class="dev">
        <button :class="sso || passwords ? 'big' : 'primary big'" :disabled="!!busy" @click="continueAsTemporaryUser">
          {{ busy === "dev" ? "Signing in…" : "Continue as a temporary user" }}
        </button>
        <p class="small muted">
          Development mode: you get a new user with a random name and no password.
          After you sign out you can't sign back in as that user.
        </p>
      </div>
      <dl v-if="info" class="facts small muted">
        <div><dt>Server</dt><dd>fast-chat-server {{ info.version }}</dd></div>
        <div><dt>Federation</dt><dd>{{ info.federation.mode }}</dd></div>
        <div><dt>Room version</dt><dd>{{ info.default_room_version }}</dd></div>
      </dl>
      <p class="small muted">Homeserver: <span class="mono">{{ config.homeserverUrl }}</span></p>
    </div>
  </div>
</template>

<style scoped>
.login { height: 100%; display: flex; align-items: center; justify-content: center; background: radial-gradient(circle at 20% 10%, var(--accent-soft), transparent 45%), radial-gradient(circle at 85% 90%, var(--agent-soft), transparent 40%), var(--bg); overflow-y: auto; }
.card { background: var(--modal); border-radius: 8px; padding: 2.5rem 2.25rem; width: min(28rem, 92vw); text-align: center; box-shadow: var(--shadow); margin: 1rem 0; }
.logo { font-size: 2.5rem; }
h1 { margin: 0.5rem 0; font-size: 1.5rem; }
.big { font-size: 1rem; padding: 0.6rem 1.4rem; margin: 1rem 0; }
.password-form { text-align: left; margin-top: 1.25rem; }
.password-form input { width: 100%; margin-bottom: 0.75rem; }
.password-form .big { width: 100%; margin: 0.5rem 0 0.25rem; }
.hint, .password-form .error { margin: -0.5rem 0 0.75rem; }
.switch { text-align: center; margin: 0.5rem 0 0; }
.divider { display: flex; align-items: center; gap: 0.75rem; margin: 1rem 0 0; }
.divider::before, .divider::after { content: ""; flex: 1; border-top: 1px solid var(--border); }
.dev { border-top: 1px solid var(--border); margin: 0.25rem 0 1rem; padding-top: 0.5rem; }
.dev .big { margin: 0.75rem 0 0.4rem; }
.dev p { margin: 0; }
.facts { display: flex; justify-content: center; gap: 1.25rem; margin: 0.5rem 0; }
.facts dt { font-weight: 600; }
.facts dd { margin: 0; }

@media (max-width: 30rem) {
  .card { padding: 1.75rem 1.25rem; }
  .facts { flex-wrap: wrap; gap: 0.4rem 1rem; }
}
</style>
