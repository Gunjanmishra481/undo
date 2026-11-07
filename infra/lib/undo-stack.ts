import * as path from 'node:path'
import { ArnFormat, CfnOutput, Duration, IgnoreMode, RemovalPolicy, Size, Stack, StackProps } from 'aws-cdk-lib'
import * as budgets from 'aws-cdk-lib/aws-budgets'
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront'
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins'
import * as cloudwatch from 'aws-cdk-lib/aws-cloudwatch'
import * as cwActions from 'aws-cdk-lib/aws-cloudwatch-actions'
import * as ec2 from 'aws-cdk-lib/aws-ec2'
import * as ecrAssets from 'aws-cdk-lib/aws-ecr-assets'
import * as ecs from 'aws-cdk-lib/aws-ecs'
import * as elbv2 from 'aws-cdk-lib/aws-elasticloadbalancingv2'
import * as iam from 'aws-cdk-lib/aws-iam'
import * as logs from 'aws-cdk-lib/aws-logs'
import * as rds from 'aws-cdk-lib/aws-rds'
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager'
import * as sns from 'aws-cdk-lib/aws-sns'
import * as subscriptions from 'aws-cdk-lib/aws-sns-subscriptions'
import * as cr from 'aws-cdk-lib/custom-resources'
import { Construct } from 'constructs'
import { DEMO_USER, demoPasswordCode } from './demo-password'

export const SECRET_PREFIX = 'undo/partner/'
const ORIGIN_HEADER = 'X-Undo-Origin'
const CLOUDFRONT_PREFIX_LIST = 'com.amazonaws.global.cloudfront.origin-facing'

export interface UndoStackProps extends StackProps {
  alertEmail: string
  monthlyBudgetUsd: number
  demoPassword: string
}

/**
 * The hackathon stack: a sandbox deployment holding synthetic data only (UNDO_SANDBOX=1).
 * Everything is sized down and set to delete with the stack, including the database.
 */
export class UndoStack extends Stack {
  constructor(scope: Construct, id: string, props: UndoStackProps) {
    super(scope, id, props)

    // No NAT gateway: tasks sit in public subnets and only the database is isolated.
    const vpc = new ec2.Vpc(this, 'Vpc', {
      maxAzs: 2,
      natGateways: 0,
      subnetConfiguration: [
        { name: 'public', subnetType: ec2.SubnetType.PUBLIC, cidrMask: 24 },
        { name: 'db', subnetType: ec2.SubnetType.PRIVATE_ISOLATED, cidrMask: 24 },
      ],
    })

    const db = new rds.DatabaseInstance(this, 'Db', {
      engine: rds.DatabaseInstanceEngine.postgres({ version: rds.PostgresEngineVersion.VER_17 }),
      instanceType: ec2.InstanceType.of(ec2.InstanceClass.T4G, ec2.InstanceSize.MICRO),
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_ISOLATED },
      credentials: rds.Credentials.fromGeneratedSecret('undo'),
      databaseName: 'undo',
      allocatedStorage: 20,
      storageType: rds.StorageType.GP3,
      storageEncrypted: true,
      multiAz: false,
      publiclyAccessible: false,
      backupRetention: Duration.days(1),
      deleteAutomatedBackups: true,
      deletionProtection: false,
      removalPolicy: RemovalPolicy.DESTROY, // no final snapshot: teardown deletes the data
    })

    // CloudFront sends this header, and the load balancer refuses anything without it.
    const originSecret = new secretsmanager.Secret(this, 'OriginSecret', {
      generateSecretString: { excludePunctuation: true, passwordLength: 40 },
      removalPolicy: RemovalPolicy.DESTROY,
    })
    const originValue = originSecret.secretValue.unsafeUnwrap() // a dynamic reference, not the value

    // The prefix list ID differs by region. Finding it at deploy keeps "cdk synth" free of AWS calls.
    const prefixList = new cr.AwsCustomResource(this, 'CloudFrontPrefixList', {
      onUpdate: {
        service: 'EC2',
        action: 'describeManagedPrefixLists',
        parameters: { Filters: [{ Name: 'prefix-list-name', Values: [CLOUDFRONT_PREFIX_LIST] }] },
        physicalResourceId: cr.PhysicalResourceId.of(CLOUDFRONT_PREFIX_LIST),
        outputPaths: ['PrefixLists.0.PrefixListId'],
      },
      policy: cr.AwsCustomResourcePolicy.fromSdkCalls({ resources: cr.AwsCustomResourcePolicy.ANY_RESOURCE }),
      installLatestAwsSdk: false,
      logGroup: new logs.LogGroup(this, 'PrefixListLogs', {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: RemovalPolicy.DESTROY,
      }),
    })

    const albGroup = new ec2.SecurityGroup(this, 'AlbGroup', { vpc, allowAllOutbound: true })
    albGroup.addIngressRule(
      ec2.Peer.prefixList(prefixList.getResponseField('PrefixLists.0.PrefixListId')),
      ec2.Port.tcp(80),
      'CloudFront only',
    )
    const alb = new elbv2.ApplicationLoadBalancer(this, 'Alb', {
      vpc,
      internetFacing: true,
      securityGroup: albGroup,
      vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC },
    })

    const site = new cloudfront.Distribution(this, 'Site', {
      comment: 'Undo sandbox',
      priceClass: cloudfront.PriceClass.PRICE_CLASS_200, // includes India
      defaultBehavior: {
        origin: new origins.LoadBalancerV2Origin(alb, {
          protocolPolicy: cloudfront.OriginProtocolPolicy.HTTP_ONLY,
          customHeaders: { [ORIGIN_HEADER]: originValue },
        }),
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
        allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
        // This pair is what lets the Authorization header reach the API: CloudFront strips it otherwise.
        cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
        originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER,
        functionAssociations: [
          {
            eventType: cloudfront.FunctionEventType.VIEWER_REQUEST,
            function: new cloudfront.Function(this, 'DemoPassword', {
              runtime: cloudfront.FunctionRuntime.JS_2_0,
              code: cloudfront.FunctionCode.fromInline(demoPasswordCode(props.demoPassword)),
            }),
          },
        ],
      },
    })
    const siteUrl = `https://${site.distributionDomainName}`

    const image = ecs.ContainerImage.fromDockerImageAsset(
      new ecrAssets.DockerImageAsset(this, 'Image', {
        directory: path.join(__dirname, '..', '..'),
        platform: ecrAssets.Platform.LINUX_AMD64,
        ignoreMode: IgnoreMode.DOCKER,
      }),
    )
    const cluster = new ecs.Cluster(this, 'Cluster', { vpc })

    const task = (name: string, environment: Record<string, string>, command?: string[]) => {
      const logGroup = new logs.LogGroup(this, `${name}Logs`, {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: RemovalPolicy.DESTROY,
      })
      const definition = new ecs.FargateTaskDefinition(this, `${name}Task`, { cpu: 256, memoryLimitMiB: 512 })
      const container = definition.addContainer(name, {
        image,
        command,
        logging: ecs.LogDrivers.awsLogs({ logGroup, streamPrefix: name.toLowerCase() }),
        environment: {
          AWS_REGION: this.region,
          UNDO_DB_HOST: db.dbInstanceEndpointAddress,
          UNDO_DB_PORT: db.dbInstanceEndpointPort,
          UNDO_DB_NAME: 'undo',
          UNDO_SECRET_STORE: 'aws',
          UNDO_SECRET_PREFIX: SECRET_PREFIX,
          UNDO_LLM: 'offline',
          UNDO_FOLLOWUP_SECONDS: '60',
          ...environment,
        },
        secrets: {
          UNDO_DB_USER: ecs.Secret.fromSecretsManager(db.secret!, 'username'),
          UNDO_DB_PASSWORD: ecs.Secret.fromSecretsManager(db.secret!, 'password'),
        },
      })
      return { definition, container, logGroup }
    }

    const service = (name: string, taskDefinition: ecs.FargateTaskDefinition, extra: Partial<ecs.FargateServiceProps> = {}) => {
      const svc = new ecs.FargateService(this, name, {
        cluster,
        taskDefinition,
        desiredCount: 1,
        assignPublicIp: true, // how tasks reach the internet without a NAT gateway
        vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC },
        minHealthyPercent: 100,
        maxHealthyPercent: 200,
        circuitBreaker: { rollback: true },
        ...extra,
      })
      db.connections.allowDefaultPortFrom(svc)
      return svc
    }

    const secretArn = this.formatArn({
      service: 'secretsmanager',
      resource: 'secret',
      resourceName: `${SECRET_PREFIX}*`,
      arnFormat: ArnFormat.COLON_RESOURCE_NAME,
    })

    const api = task('Api', {
      UNDO_SANDBOX: '1',
      UNDO_INLINE_WORKER: '0',
      UNDO_CORS_ORIGINS: siteUrl,
    })
    api.container.addPortMappings({ containerPort: 8080 })
    // The API creates the sandbox partner's secret on first start; admin one-off tasks use this role too.
    api.definition.addToTaskRolePolicy(
      new iam.PolicyStatement({
        actions: ['secretsmanager:GetSecretValue', 'secretsmanager:CreateSecret', 'secretsmanager:PutSecretValue'],
        resources: [secretArn],
      }),
    )
    const apiService = service('ApiService', api.definition, { healthCheckGracePeriod: Duration.seconds(90) })

    const listener = alb.addListener('Http', {
      port: 80,
      open: false,
      defaultAction: elbv2.ListenerAction.fixedResponse(403, { contentType: 'text/plain', messageBody: 'Forbidden' }),
    })
    const targets = listener.addTargets('Api', {
      priority: 1,
      conditions: [elbv2.ListenerCondition.httpHeader(ORIGIN_HEADER, [originValue])],
      port: 8080,
      protocol: elbv2.ApplicationProtocol.HTTP,
      targets: [apiService],
      deregistrationDelay: Duration.seconds(10),
      healthCheck: { path: '/api/health', interval: Duration.seconds(15), healthyThresholdCount: 2 },
    })

    // The sandbox bank lives in the API, so the worker reaches it through the public URL.
    const worker = task('Worker', { UNDO_SANDBOX: '0', UNDO_SANDBOX_URL: `${siteUrl}/sandbox/partner` }, ['worker'])
    worker.definition.addToTaskRolePolicy(
      new iam.PolicyStatement({ actions: ['secretsmanager:GetSecretValue'], resources: [secretArn] }),
    )
    const workerService = service('WorkerService', worker.definition)
    workerService.node.addDependency(apiService) // the API runs the migrations

    // ---------------- alerts ----------------

    const alerts = new sns.Topic(this, 'Alerts')
    alerts.addSubscription(new subscriptions.EmailSubscription(props.alertEmail))
    const notify = new cwActions.SnsAction(alerts)

    const alarm = (name: string, description: string, options: cloudwatch.CreateAlarmOptions, metric: cloudwatch.IMetric) => {
      const a = new cloudwatch.Alarm(this, name, { alarmDescription: description, metric, ...options })
      a.addAlarmAction(notify)
      a.addOkAction(notify)
    }
    const above = cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD
    const below = cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD
    const quiet = cloudwatch.TreatMissingData.NOT_BREACHING
    const fiveMinutes = { period: Duration.minutes(5) }

    alarm('ApiErrors', 'The API returned 5 or more 5xx responses in 5 minutes.',
      { threshold: 5, evaluationPeriods: 1, comparisonOperator: above, treatMissingData: quiet },
      targets.metrics.httpCodeTarget(elbv2.HttpCodeTarget.TARGET_5XX_COUNT, { ...fiveMinutes, statistic: 'Sum' }))
    alarm('ApiUnhealthy', 'The load balancer has no healthy API task.',
      { threshold: 1, evaluationPeriods: 3, comparisonOperator: above, treatMissingData: quiet },
      targets.metrics.unhealthyHostCount({ period: Duration.minutes(1), statistic: 'Maximum' }))
    alarm('ApiMemory', 'The API task is above 85% memory.',
      { threshold: 85, evaluationPeriods: 3, comparisonOperator: above, treatMissingData: quiet },
      apiService.metricMemoryUtilization(fiveMinutes))
    // A stopped service reports no CPU figures, so the missing data is what raises this alarm.
    alarm('WorkerDown', 'The worker is not running: timers and webhooks have stopped.',
      { threshold: 0, evaluationPeriods: 3, comparisonOperator: below, treatMissingData: cloudwatch.TreatMissingData.BREACHING },
      workerService.metricCpuUtilization({ period: Duration.minutes(1) }))
    const tickFailures = new logs.MetricFilter(this, 'WorkerTickFailures', {
      logGroup: worker.logGroup,
      filterPattern: logs.FilterPattern.literal('"worker tick failed"'),
      metricNamespace: 'Undo',
      metricName: 'WorkerTickFailures',
      metricValue: '1',
    })
    alarm('WorkerFailing', 'The worker logged 3 or more failed ticks in 5 minutes.',
      { threshold: 3, evaluationPeriods: 1, comparisonOperator: above, treatMissingData: quiet },
      tickFailures.metric({ ...fiveMinutes, statistic: 'Sum' }))
    alarm('WorkerMemory', 'The worker task is above 85% memory.',
      { threshold: 85, evaluationPeriods: 3, comparisonOperator: above, treatMissingData: quiet },
      workerService.metricMemoryUtilization(fiveMinutes))
    alarm('DbCpu', 'The database is above 80% CPU.',
      { threshold: 80, evaluationPeriods: 3, comparisonOperator: above, treatMissingData: quiet },
      db.metricCPUUtilization(fiveMinutes))
    alarm('DbStorage', 'The database has under 2 GiB of storage left.',
      { threshold: Size.gibibytes(2).toBytes(), evaluationPeriods: 1, comparisonOperator: below, treatMissingData: quiet },
      db.metricFreeStorageSpace(fiveMinutes))

    // Covers the whole AWS account, and only sends an email: it does not stop any spending.
    new budgets.CfnBudget(this, 'Budget', {
      budget: {
        budgetName: 'undo-monthly',
        budgetType: 'COST',
        timeUnit: 'MONTHLY',
        budgetLimit: { amount: props.monthlyBudgetUsd, unit: 'USD' },
      },
      notificationsWithSubscribers: [
        {
          notification: {
            notificationType: 'ACTUAL',
            comparisonOperator: 'GREATER_THAN',
            threshold: 100,
            thresholdType: 'PERCENTAGE',
          },
          subscribers: [{ subscriptionType: 'EMAIL', address: props.alertEmail }],
        },
      ],
    })

    new CfnOutput(this, 'SiteUrl', { value: siteUrl })
    new CfnOutput(this, 'DemoUser', { value: DEMO_USER })
  }
}
