variable "name_prefix" {
  type = string
}

variable "raw_bucket_arn" {
  type = string
}

variable "models_bucket_arn" {
  type = string
}

variable "data_kms_key_arn" {
  type = string
}

variable "enable_serverless_endpoint" {
  description = "Option B (SageMaker Serverless Inference). Default false = in-process scoring in the API."
  type        = bool
  default     = false
}

variable "inference_image_uri" {
  description = "SageMaker sklearn inference image URI (only used if the endpoint is enabled)"
  type        = string
  default     = ""
}

variable "model_data_url" {
  description = "s3://.../model.tar.gz of the approved model (only used if the endpoint is enabled)"
  type        = string
  default     = ""
}
