// Tears everything down: the stack, then the partner secrets the app created at runtime
// (those aren't stack resources, so "cdk destroy" alone would leave them billing).
// This permanently deletes the database, with no final snapshot.
import { spawnSync } from 'node:child_process'

const REGION = 'ap-south-1'
const PREFIX = 'undo/partner/'

function run(command, capture = false) {
  const result = spawnSync(command, { shell: true, stdio: capture ? ['inherit', 'pipe', 'inherit'] : 'inherit', encoding: 'utf8' })
  if (result.status !== 0) process.exit(result.status ?? 1)
  return result.stdout
}

run('npx cdk destroy --force')

const list = `aws secretsmanager list-secrets --region ${REGION} --filters Key=name,Values=${PREFIX} --query "SecretList[].Name" --output json`
for (const name of JSON.parse(run(list, true))) {
  run(`aws secretsmanager delete-secret --region ${REGION} --secret-id ${name} --force-delete-without-recovery`)
  console.log(`deleted ${name}`)
}
console.log('Undo is gone. Only the small CDKToolkit bootstrap stack remains.')
