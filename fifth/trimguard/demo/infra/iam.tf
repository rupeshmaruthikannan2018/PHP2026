data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

# ---- api: jsonencode, wildcard actions on wildcard resources ---------------
resource "aws_iam_role" "api" {
  name               = "shop-api"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

resource "aws_iam_role_policy" "api" {
  name = "api"
  role = aws_iam_role.api.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # The API reads invoices and stores new ones.
        Sid      = "Storage"
        Effect   = "Allow"
        Action   = "s3:*"
        Resource = "*"
      },
      {
        Sid    = "Orders"
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem", # checkout
          "dynamodb:DeleteItem",
          "dynamodb:DeleteTable",
          "dynamodb:CreateBackup",
        ]
        Resource = "*"
      },
      {
        Sid      = "Secrets"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue", "secretsmanager:PutSecretValue", "secretsmanager:DeleteSecret"]
        Resource = aws_secretsmanager_secret.payments.arn
      },
      {
        Sid      = "NeverTouchExports"
        Effect   = "Deny"
        Action   = "s3:DeleteBucket"
        Resource = "*"
      },
    ]
  })
}

resource "aws_lambda_function" "api" {
  function_name = "shop-api"
  role          = aws_iam_role.api.arn
  handler       = "app.handler"
  runtime       = "python3.13"
  filename      = "${path.module}/app.zip"
}

resource "aws_lambda_function_url" "api" {
  function_name      = aws_lambda_function.api.function_name
  authorization_type = "NONE"
}

# ---- deployer: can quietly become administrator ----------------------------
resource "aws_iam_user" "deployer" {
  name = "shop-deployer"
}

data "aws_iam_policy_document" "deployer" {
  statement {
    sid       = "Functions"
    actions   = ["lambda:*"]
    resources = ["*"]
  }

  statement {
    sid = "Roles"
    actions = [
      "iam:PassRole",
      "iam:GetRole",
      "iam:AttachRolePolicy",
      "iam:CreatePolicyVersion",
      "iam:PutRolePolicy",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_policy" "deployer" {
  name   = "shop-deployer"
  policy = data.aws_iam_policy_document.deployer.json
}

resource "aws_iam_user_policy_attachment" "deployer" {
  user       = aws_iam_user.deployer.name
  policy_arn = aws_iam_policy.deployer.arn
}

# ---- reports: AdministratorAccess "just to get it working" ------------------
resource "aws_iam_role" "reports" {
  name               = "shop-reports"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

resource "aws_iam_role_policy_attachment" "reports_admin" {
  role       = aws_iam_role.reports.name
  policy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"
}

# ---- notifier: heredoc JSON; its messages are invisible to the trail --------
resource "aws_iam_role" "notifier" {
  name               = "shop-notifier"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

resource "aws_iam_role_policy" "notifier" {
  name   = "notifier"
  role   = aws_iam_role.notifier.name
  policy = <<-JSON
    {
      "Version": "2012-10-17",
      "Statement": [
        {
          "Sid": "Alerts",
          "Effect": "Allow",
          "Action": ["sns:Publish", "sns:DeleteTopic", "sns:SetTopicAttributes"],
          "Resource": "${aws_sns_topic.alerts.arn}"
        }
      ]
    }
  JSON
}

# ---- break glass: unused on purpose ----------------------------------------
resource "aws_iam_role" "breakglass" {
  name = "shop-breakglass"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { AWS = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:root" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "breakglass" {
  role       = aws_iam_role.breakglass.name
  policy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"
}

# ---- one module, two workers -----------------------------------------------
module "worker" {
  source   = "./modules/worker"
  for_each = toset(["email", "resize"])
  name     = "shop-${each.key}"
  queue    = aws_sqs_queue.jobs.arn
  bucket   = aws_s3_bucket.assets.arn
  trust    = data.aws_iam_policy_document.lambda_trust.json
}
