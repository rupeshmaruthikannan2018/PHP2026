terraform {
  required_providers {
    aws = { source = "hashicorp/aws" }
  }
}
provider "aws" {
  region = "us-east-1"
  access_key = "test"
  secret_key = "test"
  skip_credentials_validation = true
  skip_metadata_api_check = true
  skip_requesting_account_id = true
}
variable "write" { default = true }
variable "ports" { default = [22, 443] }
variable "tables" { default = { orders = ["GetItem", "PutItem"], people = ["Scan"] } }
locals {
  buckets = [for n in ["raw", "clean"] : "acme-${n}"]
  extra = var.write ? ["s3:PutObject"] : []
}
resource "aws_s3_bucket" "b" {
  for_each = toset(local.buckets)
  bucket = each.key
}
resource "aws_iam_role" "r" {
  count = 2
  name = "r${count.index}"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "ec2.amazonaws.com" } }] })
}
resource "aws_iam_role_policy" "loop" {
  name = "loop"
  role = "r0"
  policy = jsonencode({ Version = "2012-10-17", Statement = [for t, a in var.tables : { Effect = "Allow", Action = [for x in a : "dynamodb:${x}"], Resource = "arn:aws:dynamodb:us-east-1:111122223333:table/${t}" }] })
}
resource "aws_iam_role_policy" "cond" {
  name = "cond"
  role = "r0"
  policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow", Action = concat(["s3:GetObject"], local.extra), Resource = [for b in local.buckets : "arn:aws:s3:::${b}/*"] }] })
}
data "aws_iam_policy_document" "base" {
  statement {
    sid = "One"
    actions = ["sqs:SendMessage"]
    resources = ["*"]
  }
}
data "aws_iam_policy_document" "dyn" {
  source_policy_documents = [data.aws_iam_policy_document.base.json]
  dynamic "statement" {
    for_each = var.tables
    content {
      sid = title(statement.key)
      actions = formatlist("dynamodb:%s", statement.value)
      resources = ["arn:aws:dynamodb:*:*:table/${statement.key}"]
    }
  }
}
resource "aws_iam_role_policy" "dyn" {
  name = "dyn"
  role = "r1"
  policy = var.write ? data.aws_iam_policy_document.dyn.json : data.aws_iam_policy_document.base.json
}
resource "aws_iam_role_policy" "tpl" {
  name = "tpl"
  role = "r1"
  policy = templatefile("${path.module}/p.json.tpl", { queue = "jobs", acts = ["sqs:ReceiveMessage", "sqs:DeleteMessage"] })
}
resource "aws_security_group" "sg" {
  name = "sg"
  dynamic "ingress" {
    for_each = var.ports
    iterator = p
    content {
      from_port = p.value
      to_port = p.value
      protocol = "tcp"
      cidr_blocks = p.value == 22 ? ["0.0.0.0/0"] : ["10.0.0.0/8"]
    }
  }
}
module "kid" {
  source = "./mod"
  for_each = var.tables
  name = each.key
  acts = each.value
}
output "bk" { value = values(aws_s3_bucket.b)[*].bucket }
output "mods" { value = module.kid["orders"].label }
