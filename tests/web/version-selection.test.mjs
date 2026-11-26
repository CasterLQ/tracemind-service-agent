import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { createProcessingClient } from "../../frontend/src/api/processing.mjs";

const require = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
);
const ts = require("typescript");
const vue = require("vue");

test("version refresh preserves the reviewed selection and clears its note when selection disappears", async () => {
  const source = await readFile(
    new URL("../../frontend/src/components/VersionPanel.vue", import.meta.url),
    "utf8",
  );
  const script = source.split('<script setup lang="ts">')[1].split("</script>")[0];
  const ast = ts.createSourceFile("version.ts", script, ts.ScriptTarget.Latest, true);
  const statements = ast.statements
    .filter(node => !ts.isImportDeclaration(node))
    .map(node => node.getText(ast))
    .join("\n");
  const code = ts.transpileModule(statements, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const versionA = {
    version_id: "a",
    name: "A",
    sources: [],
    check: { passed: true },
  };
  const versionB = {
    version_id: "b",
    name: "B",
    sources: [],
    check: { passed: true },
  };
  let response = [versionA];
  const dependencies = {
    ...vue,
    createProcessingClient,
    defineProps: () => ({
      token: "fixture",
      kb: "kb-a",
      sources: [],
      canWrite: true,
      admin: true,
    }),
    defineEmits: () => () => {},
    onMounted: () => {},
    onBeforeUnmount: () => {},
    ApiError: class extends Error {},
    apiRequest: async (path) => {
      if (path.endsWith("/versions"))
        return { versions: response, current: "a", releases: [] };
      if (path.endsWith("/feedback")) return { feedback: [] };
      if (path.endsWith("/jobs")) return { jobs: [] };
      throw new Error("Unexpected request " + path);
    },
  };
  const scope = vue.effectScope();
  try {
    const panel = scope.run(() =>
      new Function(
        ...Object.keys(dependencies),
        code + "\nreturn {refresh, selectedVersion, reviewNote};",
      )(...Object.values(dependencies)),
    );
    await panel.refresh();
    await vue.nextTick();
    panel.reviewNote.value = "Reviewed original A";
    response = [versionB, versionA];
    await panel.refresh();
    await vue.nextTick();
    assert.equal(panel.selectedVersion.value.version_id, "a");
    assert.equal(panel.reviewNote.value, "Reviewed original A");
    response = [versionB];
    await panel.refresh();
    await vue.nextTick();
    assert.equal(panel.selectedVersion.value.version_id, "b");
    assert.equal(panel.reviewNote.value, "");
  } finally {
    scope.stop();
  }
});
