output "ingest_state_machine_arn" {
  value = aws_sfn_state_machine.ingest.arn
}

output "retrain_state_machine_arn" {
  value = aws_sfn_state_machine.retrain.arn
}

output "lambda_function_names" {
  value = { for k, f in aws_lambda_function.this : k => f.function_name }
}
