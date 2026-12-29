# The Iris flower app on this computer, listening on this computer only.
# It uses the container name MercurivOps uses, so MercurivOps measures it and Grafana shows it.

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

variable "app_name" {
  description = "Container name MercurivOps gave this project's app."
  default     = "mercurivops-app-4496208daef7"
}

variable "app_commit" {
  description = "Version to run. MercurivOps must have built it on this computer first."
  default     = "2767dd3515cea6bcd7f25e9e8ba260e0062e5a25"
}

variable "app_port" {
  default = 53000
}

data "docker_image" "app" {
  name = "${var.app_name}:${var.app_commit}"
}

resource "docker_container" "app" {
  name          = var.app_name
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

output "predict_address" {
  value = "http://127.0.0.1:${var.app_port}/predict?features=5.1,3.5,1.4,0.2"
}

output "grafana_address" {
  value = "http://127.0.0.1:3002/d/mercurivops-apps"
}
