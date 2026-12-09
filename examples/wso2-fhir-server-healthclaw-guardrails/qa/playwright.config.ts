import { defineConfig } from '@playwright/test';

// QA for the WSO2 FHIR Server example.
//
// No `webServer`: this suite tests a stack that is ALREADY up
// (`docker compose up -d` + `./scripts/seed-wso2-fhir.sh`), because what is
// under test is the composition, not the Flask app. A config that started its
// own server would pass with the FHIR server absent, which is the outcome this
// suite exists to rule out.
//
// Unlike the Aidbox example's suite this one makes HTTP requests only. It
// opens no page, so it needs no browser download (`npm install` is enough) and
// records no video.
export default defineConfig({
  testDir: '.',
  fullyParallel: false,
  workers: 1,
  timeout: 60_000,
  reporter: [['list']],
  outputDir: './artifacts',
});
