# What the live test builds in your account. Every name starts with trimguard-live-, every
# permission is limited to those names, and nothing here costs money at this size.
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

variable "id" {
  type = string
}

variable "region" {
  type = string
}

provider "aws" {
  region = var.region
}

data "aws_caller_identity" "me" {}

locals {
  name  = "trimguard-live-${var.id}"
  roles = "arn:aws:iam::${data.aws_caller_identity.me.account_id}:role/${local.name}-*"
}

resource "aws_ssm_parameter" "config" {
  name  = "/${local.name}/config"
  type  = "String"
  value = "hello"

  lifecycle {
    ignore_changes = [value]
  }
}

resource "aws_ssm_parameter" "secret" {
  name  = "/${local.name}/secret"
  type  = "String"
  value = "not-a-real-secret"
}

resource "aws_sqs_queue" "jobs" {
  name = "${local.name}-jobs"
}

resource "aws_iam_user" "worker" {
  name = "${local.name}-worker"
}

# Too wide on purpose: the worker only ever takes on the app role.
resource "aws_iam_user_policy" "worker" {
  name = "worker"
  user = aws_iam_user.worker.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "sts:AssumeRole", Resource = local.roles },
      { Effect = "Allow", Action = "ssm:*", Resource = "arn:aws:ssm:*:*:parameter/${local.name}/*" },
    ]
  })
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = [aws_iam_user.worker.arn]
    }
  }
}

resource "aws_iam_role" "app" {
  name               = "${local.name}-app"
  assume_role_policy = data.aws_iam_policy_document.trust.json
}

# Too wide on purpose: the app reads and writes one setting and uses one queue.
resource "aws_iam_role_policy" "app" {
  name = "app"
  role = aws_iam_role.app.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "ssm:*", Resource = "arn:aws:ssm:*:*:parameter/${local.name}/*" },
      { Effect = "Allow", Action = "sqs:*", Resource = "arn:aws:sqs:*:*:${local.name}-*" },
      { Effect = "Allow", Action = ["iam:PutRolePolicy", "iam:GetRole"], Resource = local.roles },
    ]
  })
}

# Nobody uses this one. The app could give it more rights, and the worker could take it on.
resource "aws_iam_role" "spare" {
  name               = "${local.name}-spare"
  assume_role_policy = data.aws_iam_policy_document.trust.json
}
