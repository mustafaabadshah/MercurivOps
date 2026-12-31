# One app on this computer, as MercurivOps runs it: loopback only, limited, and without MercurivOps settings.
# MercurivOps fills in the variables. It never applies any other Terraform file.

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
  type = string
}

variable "app_name" {
  type = string
  validation {
    condition     = can(regex("^mercurivops-app-[0-9a-f]{12}$", var.app_name))
    error_message = "Only an app that MercurivOps named can be run."
  }
}

variable "app_commit" {
  type = string
  validation {
    condition     = can(regex("^[0-9a-f]{40}$", var.app_commit))
    error_message = "The version must be a full commit id."
  }
}

variable "app_port" {
  description = "Port on this computer."
  type        = number
}

variable "inside_port" {
  description = "Port the app listens on, from its Dockerfile."
  type        = number
}

variable "keeps_data" {
  description = "The Dockerfile says VOLUME /data: what the app saves there outlives one version."
  type        = bool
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
  # Otherwise only looking at a stopped app deletes it, before the owner approved anything.
  must_run = false

  capabilities {
    drop = ["ALL"]
  }

  ports {
    ip       = "127.0.0.2" # never 127.0.0.1: the browser would send the MercurivOps sign-in to the app
    internal = var.inside_port
    external = var.app_port
  }

  dynamic "volumes" {
    for_each = var.keeps_data ? [1] : []
    content {
      volume_name    = "${var.app_name}-data"
      container_path = "/data"
    }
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
    label = "mercurivops.managed_by"
    value = "terraform"
  }
}
