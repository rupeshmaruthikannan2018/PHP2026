variable "name" { type = string }
variable "queue" { type = string }
variable "bucket" { type = string }
variable "trust" { type = string }

resource "aws_iam_role" "this" {
  name               = var.name
  assume_role_policy = var.trust
}

resource "aws_iam_role_policy" "this" {
  role = aws_iam_role.this.id
  name = "worker"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:DeleteQueue", "sqs:SetQueueAttributes"]
        Resource = var.queue
      },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = "${var.bucket}/*"
      },
      {
        Effect   = "Allow"
        Action   = "ec2:*"
        Resource = "*"
      },
    ]
  })
}

output "role_arn" {
  value = aws_iam_role.this.arn
}
