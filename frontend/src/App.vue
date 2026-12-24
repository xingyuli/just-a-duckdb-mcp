<script setup lang="ts">
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  NMessageProvider,
  NConfigProvider,
  NGlobalStyle,
  NMenu,
  NLayout,
  type GlobalThemeOverrides,
  type MenuOption,
} from "naive-ui";

const environmentLabels = {
  development: "Development environment",
  live: "Live environment",
  local: "Local environment",
  unknown: "Environment unavailable",
};

const props = defineProps<{ environment: keyof typeof environmentLabels }>();
const environmentLabel = environmentLabels[props.environment];
document.title = `${environmentLabel} | DuckDB MCP`;

const environmentThemes: Partial<Record<typeof props.environment, GlobalThemeOverrides>> = {
  development: {
    common: {
      bodyColor: "#f7f3fe",
      primaryColor: "#52329c",
      primaryColorHover: "#6544ad",
      primaryColorPressed: "#42277e",
      primaryColorSuppl: "#6544ad",
    },
    Menu: { borderColorHorizontal: "#52329c" },
  },
  live: {
    common: {
      bodyColor: "#eff5f9",
      primaryColor: "#1c557b",
      primaryColorHover: "#2b6b95",
      primaryColorPressed: "#164462",
      primaryColorSuppl: "#2b6b95",
    },
    Menu: {
      borderColorHorizontal: "#d8eaf6",
      itemTextColorInverted: "#d8eaf6",
      itemTextColorHorizontalInverted: "#d8eaf6",
    },
  },
};

const route = useRoute();
const router = useRouter();

const showNav = computed(() => route.name != null && route.name !== "login");

const menuOptions: MenuOption[] = [
  { label: "Connections", key: "connections" },
  { label: "Projects", key: "projects" },
  { label: "Tokens", key: "tokens" },
  { label: "Scripts", key: "scripts" },
  { label: "Routes", key: "routes" },
];

function handleMenuUpdate(key: string) {
  router.push(`/${key}`);
}
</script>

<template>
  <NConfigProvider :theme-overrides="environmentThemes[environment]">
    <NGlobalStyle />
    <NMessageProvider>
      <NLayout :data-environment="environment">
        <header class="app-header">
          <nav v-if="showNav" aria-label="Web UI">
            <NMenu
              :value="route.name as string"
              :options="menuOptions"
              mode="horizontal"
              :inverted="environment === 'live'"
              responsive
              @update:value="handleMenuUpdate"
            />
          </nav>
          <span v-else class="app-brand">DuckDB MCP</span>
          <span class="environment-label">{{ environmentLabel }}</span>
        </header>
        <router-view />
      </NLayout>
    </NMessageProvider>
  </NConfigProvider>
</template>

<style scoped>
.app-header {
  --header-color: #fff;
  --header-text: #26313c;
  --label-color: #e9eef2;
  --label-text: #26313c;

  box-sizing: border-box;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 60px;
  padding: 8px clamp(12px, 3vw, 24px);
  background: var(--header-color);
  color: var(--header-text);
}

[data-environment="development"] .app-header {
  --header-color: #ede5ff;
  --header-text: #312252;
  --label-color: #52329c;
  --label-text: #fff;
}

[data-environment="live"] .app-header {
  --header-color: #14334a;
  --header-text: #fff;
  --label-color: #d8eaf6;
  --label-text: #14334a;
}

.app-header nav {
  flex: 1;
  min-width: 0;
}

.app-brand {
  font-size: 18px;
  font-weight: 600;
}

.environment-label {
  padding: 4px 10px;
  border-radius: 4px;
  background: var(--label-color);
  color: var(--label-text);
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
}

@media (max-width: 600px) {
  .app-header {
    flex-wrap: wrap;
    gap: 4px 8px;
  }

  .app-header nav {
    order: 1;
    flex-basis: 100%;
  }

  .app-header :deep(.n-menu-item-content) {
    padding-inline: 10px;
  }

  .app-brand {
    font-size: 16px;
  }

  .environment-label {
    margin-inline-start: auto;
    padding-inline: 8px;
    font-size: 12px;
  }
}
</style>
