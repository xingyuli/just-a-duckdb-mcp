<script setup lang="ts">
import { NMessageProvider, NConfigProvider } from "naive-ui";
</script>

<template>
  <NConfigProvider>
    <NMessageProvider>
      <router-view />
    </NMessageProvider>
  </NConfigProvider>
</template>