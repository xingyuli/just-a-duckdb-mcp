<script setup lang="ts">
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  NMessageProvider,
  NConfigProvider,
  NMenu,
  NLayout,
  NLayoutHeader,
  type MenuOption,
} from "naive-ui";

const route = useRoute();
const router = useRouter();

const showNav = computed(() => route.name !== "login");

const menuOptions: MenuOption[] = [
  { label: "Connections", key: "connections" },
  { label: "Tokens", key: "tokens" },
  { label: "Scripts", key: "scripts" },
  { label: "Routes", key: "routes" },
];

function handleMenuUpdate(key: string) {
  router.push(`/${key}`);
}
</script>

<template>
  <NConfigProvider>
    <NMessageProvider>
      <NLayout v-if="showNav">
        <NLayoutHeader bordered>
          <NMenu
            :value="route.name as string"
            :options="menuOptions"
            mode="horizontal"
            @update:value="handleMenuUpdate"
          />
        </NLayoutHeader>
        <router-view />
      </NLayout>
      <router-view v-else />
    </NMessageProvider>
  </NConfigProvider>
</template>
