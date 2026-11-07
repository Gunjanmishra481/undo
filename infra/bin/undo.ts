import { randomBytes } from 'node:crypto'
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import * as path from 'node:path'
import { App } from 'aws-cdk-lib'
import { UndoStack } from '../lib/undo-stack'

// The demo password is made once and kept in this gitignored file, so redeploys don't change it.
const passwordFile = path.join(__dirname, '..', '.demo-password')
if (!existsSync(passwordFile)) writeFileSync(passwordFile, randomBytes(9).toString('base64url'))
const demoPassword = readFileSync(passwordFile, 'utf8').trim()

const app = new App()
new UndoStack(app, 'Undo', {
  env: { account: process.env.CDK_DEFAULT_ACCOUNT, region: 'ap-south-1' },
  alertEmail: app.node.getContext('alertEmail'),
  monthlyBudgetUsd: app.node.getContext('monthlyBudgetUsd'),
  demoPassword,
})
