{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":${jsonencode(acts)},"Resource":"arn:aws:sqs:*:*:${queue}"}]}
