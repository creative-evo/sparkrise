import {defineConfig} from '@playwright/test'
if (!process.env.W2_OUTPUT || !process.env.W2_ADMIN) throw Error('isolated.py required')
export default defineConfig({
  testDir:'.',testMatch:'routes.spec.ts',timeout:40000,workers:1,fullyParallel:false,
  retries:0,forbidOnly:true,reporter:[['./reporter.ts']],preserveOutput:'never',
  outputDir:process.env.W2_OUTPUT+'/pw',expect:{timeout:3500},
  use:{launchOptions:{args:['--ignore-certificate-errors-spki-list='+process.env.W2_PIN]},browserName:'chromium',locale:'zh-CN',timezoneId:'Asia/Shanghai',serviceWorkers:'block',
    viewport:{width:1440,height:900},acceptDownloads:false,trace:'off',video:'off',screenshot:'off',
    actionTimeout:4000,navigationTimeout:8000}
})
