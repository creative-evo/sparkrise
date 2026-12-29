import { defineConfig } from '@playwright/test'
import { work } from './runner/policy.mjs'

if (!process.env.SR_W1_PLAN) throw new Error('Use runner/run.mjs')
export default defineConfig({
  testDir:'./specs',testMatch:/Q(01-identity|05-assets|22-runtime)\.spec\.ts$/,
  workers:1,fullyParallel:false,retries:0,forbidOnly:true,maxFailures:1,
  timeout:60000,globalTimeout:200000,expect:{timeout:8000},
  preserveOutput:'never',outputDir:work+'/playwright',reporter:[['./reporters/safe.ts']],
  use:{browserName:'chromium',locale:'zh-CN',timezoneId:'Asia/Shanghai',
    viewport:{width:1440,height:900},serviceWorkers:'block',ignoreHTTPSErrors:false,
    actionTimeout:7000,navigationTimeout:15000,acceptDownloads:false,
    trace:'off',screenshot:'off',video:'off'}
})
