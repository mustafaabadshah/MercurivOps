# The CT scan app and Prometheus on this computer. Both listen on this computer only.
# They use the same names as the containers MercurivOps starts, so MercurivOps still sees and measures them.

terraform {
  required_version = ">= 1.5"
  required_providers {
    docker = {
      source  = "kreuzwerker/docker"
      version = "~> 3.6"
    }
  }
}

provider "docker" {
  host = var.docker_host
}

variable "docker_host" {
  default = "npipe:////./pipe/dockerDesktopLinuxEngine"
}

variable "app_commit" {
  description = "Version of the app to run. MercurivOps must have built it on this computer first."
  default     = "64363c290e9285c5698aaeb69d527fc82c0a195c"
}

variable "app_port" {
  default = 57820
}

locals {
  app_name = "mercurivops-app-f47022897171"
}

data "docker_image" "app" {
  name = "${local.app_name}:${var.app_commit}"
}

data "docker_image" "prometheus" {
  name = "prom/prometheus:latest"
}

resource "docker_container" "app" {
  name          = local.app_name
  image         = data.docker_image.app.id
  memory        = 768
  memory_swap   = 1536
  cpus          = "1.0"
  security_opts = ["no-new-privileges"]

  capabilities {
    drop = ["ALL"]
  }

  ports {
    ip       = "127.0.0.1"
    internal = 8080
    external = var.app_port
  }

  labels {
    label = "mercurivops.commit"
    value = var.app_commit
  }

  labels {
    label = "mercurivops.port"
    value = tostring(var.app_port)
  }

  labels {
    label = "mercurivops.previous"
    value = ""
  }
}

resource "docker_container" "prometheus" {
  name          = "mercurivops-prometheus"
  image         = data.docker_image.prometheus.id
  memory        = 300
  memory_swap   = 600
  cpus          = "1.0"
  security_opts = ["no-new-privileges"]

  capabilities {
    drop = ["ALL"]
  }

  networks_advanced {
    name = "mercurivops-monitoring"
  }

  ports {
    ip       = "127.0.0.1"
    internal = 9090
    external = 9090
  }

  upload {
    file    = "/etc/prometheus/prometheus.yml"
    content = file("${path.module}/prometheus.yml")
  }

  volumes {
    volume_name    = "mercurivops-prometheus"
    container_path = "/prometheus"
  }
}

output "app_address" {
  value = "http://127.0.0.1:${var.app_port}"
}

output "prometheus_address" {
  value = "http://127.0.0.1:9090"
}
