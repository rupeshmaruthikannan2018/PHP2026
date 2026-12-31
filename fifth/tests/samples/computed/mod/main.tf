variable "name" {}
variable "acts" {}
output "label" { value = "k-${var.name}" }
resource "aws_iam_user_policy" "p" {
  name = var.name
  user = "u"
  policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow", Action = [for a in var.acts : "dynamodb:${a}"], Resource = "*" }] })
}
