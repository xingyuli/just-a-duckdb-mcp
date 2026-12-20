<script setup lang="ts">
import { ref } from "vue";
import { useRouter } from "vue-router";
import {
  NCard,
  NForm,
  NFormItem,
  NInput,
  NButton,
  NSpace,
  NLayout,
  NLayoutContent,
  NLayoutHeader,
  useMessage,
} from "naive-ui";

const router = useRouter();
const message = useMessage();
const password = ref("");
const loading = ref(false);

async function handleLogin() {
  if (!password.value) return;
  loading.value = true;
  try {
    const resp = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: password.value }),
    });
    if (!resp.ok) {
      message.error("Invalid password");
      return;
    }
    router.push("/connections");
  } catch {
    message.error("Login failed — is the server running?");
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <NLayout>
    <NLayoutHeader bordered style="padding: 16px 24px">
      <span style="font-size: 18px; font-weight: 600">DuckDB MCP</span>
    </NLayoutHeader>
    <NLayoutContent
      style="
        display: flex;
        align-items: center;
        justify-content: center;
        min-height: calc(100vh - 60px);
      "
    >
      <NCard title="Log in" style="width: 400px">
        <NForm @submit.prevent="handleLogin">
          <NFormItem label="Password">
            <NInput
              v-model:value="password"
              type="password"
              placeholder="Enter the UI password"
              :disabled="loading"
              @keyup.enter="handleLogin"
            />
          </NFormItem>
          <NSpace justify="end">
            <NButton type="primary" attr-type="submit" :loading="loading">
              Log in
            </NButton>
          </NSpace>
        </NForm>
      </NCard>
    </NLayoutContent>
  </NLayout>
</template>