import { App } from 'aws-cdk-lib'
import { Match, Template } from 'aws-cdk-lib/assertions'
import * as vm from 'node:vm'
import { createHash } from 'node:crypto'
import { demoPasswordCode, DEMO_USER } from '../lib/demo-password'
import { UndoStack } from '../lib/undo-stack'

const template = Template.fromStack(
  new UndoStack(new App(), 'Test', {
    env: { region: 'ap-south-1' },
    alertEmail: 'alerts@example.com',
    monthlyBudgetUsd: 20,
    demoPassword: 'test-password',
  }),
)

const taskEnv = (name: string): Record<string, string> => {
  const tasks = Object.values(template.findResources('AWS::ECS::TaskDefinition'))
  const container = tasks.map((t) => t.Properties.ContainerDefinitions[0]).find((c) => c.Name === name)
  return Object.fromEntries(container.Environment.map((e: { Name: string; Value: string }) => [e.Name, e.Value]))
}

test('no NAT gateway, and the database stays private', () => {
  template.resourceCountIs('AWS::EC2::NatGateway', 0)
  template.hasResourceProperties('AWS::RDS::DBInstance', {
    DBInstanceClass: 'db.t4g.micro',
    AllocatedStorage: '20',
    StorageType: 'gp3',
    StorageEncrypted: true,
    MultiAZ: false,
    PubliclyAccessible: false,
    DeletionProtection: false,
  })
})

test('one small task each', () => {
  template.resourceCountIs('AWS::ECS::Service', 2)
  template.allResourcesProperties('AWS::ECS::Service', { DesiredCount: 1 })
  template.allResourcesProperties('AWS::ECS::TaskDefinition', { Cpu: '256', Memory: '512' })
})

test('the API does not run the worker, and the worker uses the API sandbox', () => {
  expect(taskEnv('Api')).toMatchObject({ UNDO_INLINE_WORKER: '0', UNDO_SANDBOX: '1', UNDO_SECRET_STORE: 'aws' })
  expect(taskEnv('Worker')).toMatchObject({ UNDO_SANDBOX: '0', UNDO_SECRET_STORE: 'aws' })
  expect(JSON.stringify(taskEnv('Worker').UNDO_SANDBOX_URL)).toContain('/sandbox/partner')
})

test('everything is deleted with the stack', () => {
  for (const type of ['AWS::RDS::DBInstance', 'AWS::Logs::LogGroup', 'AWS::SecretsManager::Secret']) {
    for (const resource of Object.values(template.findResources(type))) {
      expect(resource.DeletionPolicy).toBe('Delete')
    }
  }
})

test('the load balancer only answers CloudFront', () => {
  template.hasResourceProperties('AWS::ElasticLoadBalancingV2::Listener', {
    DefaultActions: [Match.objectLike({ Type: 'fixed-response', FixedResponseConfig: Match.objectLike({ StatusCode: '403' }) })],
  })
  template.hasResourceProperties('AWS::ElasticLoadBalancingV2::ListenerRule', {
    Conditions: [Match.objectLike({ Field: 'http-header' })],
  })
  const ingress = [
    ...Object.values(template.findResources('AWS::EC2::SecurityGroup')).flatMap((g) => g.Properties.SecurityGroupIngress ?? []),
    ...Object.values(template.findResources('AWS::EC2::SecurityGroupIngress')).map((r) => r.Properties),
  ]
  expect(ingress.filter((r) => r.CidrIp || r.CidrIpv6)).toEqual([])
  template.hasResourceProperties('AWS::EC2::SecurityGroupIngress', { SourcePrefixListId: Match.anyValue(), FromPort: 80 })
})

test('CloudFront passes the Authorization header to the API and caches nothing', () => {
  template.hasResourceProperties('AWS::CloudFront::Distribution', {
    DistributionConfig: Match.objectLike({
      DefaultCacheBehavior: Match.objectLike({
        CachePolicyId: '4135ea2d-6df8-44a3-9df3-4b5a84be39ad', // Managed-CachingDisabled
        OriginRequestPolicyId: '216adef6-5c7f-47e4-b989-5492eafa07d3', // Managed-AllViewer
        ViewerProtocolPolicy: 'redirect-to-https',
      }),
    }),
  })
})

test('eight alarms and the budget alert reach the email address', () => {
  template.resourceCountIs('AWS::CloudWatch::Alarm', 8)
  template.hasResourceProperties('AWS::SNS::Subscription', { Protocol: 'email', Endpoint: 'alerts@example.com' })
  template.hasResourceProperties('AWS::Budgets::Budget', {
    Budget: Match.objectLike({ BudgetLimit: { Amount: 20, Unit: 'USD' }, TimeUnit: 'MONTHLY' }),
    NotificationsWithSubscribers: [
      Match.objectLike({
        Notification: Match.objectLike({ NotificationType: 'ACTUAL', Threshold: 100 }),
        Subscribers: [{ SubscriptionType: 'EMAIL', Address: 'alerts@example.com' }],
      }),
    ],
  })
})

test('the template never holds the demo password', () => {
  expect(JSON.stringify(template.toJSON())).not.toContain('test-password')
})

describe('demo password function', () => {
  const sandbox: { handler?: (e: unknown) => { statusCode?: number; uri?: string } } = {}
  vm.runInNewContext(demoPasswordCode('s3cret') + '\nthis.handler = handler', Object.assign(sandbox, {
    require: () => ({ createHash }),
  }))
  const hit = (uri: string, authorization?: string) =>
    sandbox.handler!({ request: { uri, headers: authorization ? { authorization: { value: authorization } } : {} } })
  const basic = (password: string) => 'Basic ' + Buffer.from(`${DEMO_USER}:${password}`).toString('base64')

  test.each(['/', '/demo', '/ops', '/sandbox/session', '/sandbox/ops-session', '/v1/me/cases'])('%s needs the password', (uri) => {
    expect(hit(uri).statusCode).toBe(401)
    expect(hit(uri, basic('wrong')).statusCode).toBe(401)
    expect(hit(uri, basic('s3cret')).uri).toBe(uri)
  })

  test.each(['/v1/me/cases', '/v1/ops/cases'])('signed-in calls to %s pass: their Bearer token replaces the Basic header', (uri) => {
    expect(hit(uri, 'Bearer abc').uri).toBe(uri)
  })

  test.each(['/', '/demo', '/ops', '/sandbox/session', '/sandbox/ops-session', '/sandbox/recipient/CR1', '/v1/cases', '/v1/events', '/v1/mex', '/v1/opsx/cases'])(
    'a made-up Bearer token does not open %s',
    (uri) => expect(hit(uri, 'Bearer x').statusCode).toBe(401),
  )

  test.each(['/manifest.webmanifest', '/sw.js', '/icon-192.png', '/icon-512.png', '/sandbox/partner/undo/v1/notifications'])(
    '%s stays open',
    (uri) => expect(hit(uri).uri).toBe(uri),
  )

  test('a look-alike path is not open', () => {
    expect(hit('/sandbox/partnerx').statusCode).toBe(401)
  })
})
