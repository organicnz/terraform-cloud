terraform {
  required_version = ">= 1.5"
  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 5.47"
    }
  }
  backend "local" {}
}
provider "oci" {
  tenancy_ocid     = var.tenancy_ocid
  user_ocid        = var.user_ocid
  fingerprint      = var.fingerprint
  private_key_path = var.private_key_path
  region           = "us-ashburn-1"
}
variable "user_ocid" {
  type      = string
  sensitive = true
}
variable "fingerprint" {
  type      = string
  sensitive = true
}
variable "private_key_path" { type = string }
variable "tenancy_ocid" { type = string }
variable "ssh_public_key_path" { type = string }
variable "ssh_cidr" {
  type = string
  validation {
    condition     = can(cidrhost(var.ssh_cidr, 0)) && endswith(var.ssh_cidr, "/32")
    error_message = "Use one administrator IPv4 address with /32."
  }
}
variable "availability_domain" { type = string }
variable "instance_enabled" {
  type    = bool
  default = true
}
locals {
  tags = { Project = "oracle-a1", ManagedBy = "terraform" }
}
data "oci_core_images" "ubuntu" {
  compartment_id           = var.tenancy_ocid
  operating_system         = "Canonical Ubuntu"
  operating_system_version = "24.04"
  shape                    = "VM.Standard.A1.Flex"
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}
resource "oci_core_vcn" "site" {
  compartment_id = var.tenancy_ocid
  cidr_blocks    = ["10.42.0.0/16"]
  display_name   = "oracle-a1-ashburn"
  dns_label      = "oraclea1"
  freeform_tags  = local.tags
}
resource "oci_core_internet_gateway" "site" {
  compartment_id = var.tenancy_ocid
  vcn_id         = oci_core_vcn.site.id
  display_name   = "oracle-a1-internet"
  enabled        = true
  freeform_tags  = local.tags
}
resource "oci_core_route_table" "site" {
  compartment_id = var.tenancy_ocid
  vcn_id         = oci_core_vcn.site.id
  route_rules {
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = oci_core_internet_gateway.site.id
  }
  freeform_tags = local.tags
}
resource "oci_core_security_list" "site" {
  compartment_id = var.tenancy_ocid
  vcn_id         = oci_core_vcn.site.id
  display_name   = "oracle-a1-web-and-admin"
  egress_security_rules {
    protocol    = "all"
    destination = "0.0.0.0/0"
  }
  dynamic "ingress_security_rules" {
    for_each = { "22" = var.ssh_cidr, "80" = "0.0.0.0/0", "443" = "0.0.0.0/0" }
    content {
      protocol = "6"
      source   = ingress_security_rules.value
      tcp_options {
        min = tonumber(ingress_security_rules.key)
        max = tonumber(ingress_security_rules.key)
      }
    }
  }
  ingress_security_rules {
    protocol = "1"
    source   = "0.0.0.0/0"
    icmp_options {
      type = 3
      code = 4
    }
  }
  freeform_tags = local.tags
}
resource "oci_core_subnet" "site" {
  compartment_id    = var.tenancy_ocid
  vcn_id            = oci_core_vcn.site.id
  cidr_block        = "10.42.1.0/24"
  display_name      = "oracle-a1-public"
  dns_label         = "web"
  route_table_id    = oci_core_route_table.site.id
  security_list_ids = [oci_core_security_list.site.id]
  freeform_tags     = local.tags
}
resource "oci_core_instance" "site" {
  count               = var.instance_enabled ? 1 : 0
  compartment_id      = var.tenancy_ocid
  availability_domain = var.availability_domain
  display_name        = "oracle-free-ashburn"
  shape               = "VM.Standard.A1.Flex"
  shape_config {
    ocpus         = 2
    memory_in_gbs = 12
  }
  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.ubuntu.images[0].id
    boot_volume_size_in_gbs = 100
    boot_volume_vpus_per_gb = 10
  }
  create_vnic_details {
    subnet_id        = oci_core_subnet.site.id
    assign_public_ip = true
    hostname_label   = "oracle-a1"
  }
  metadata      = { ssh_authorized_keys = trimspace(file(pathexpand(var.ssh_public_key_path))) }
  freeform_tags = local.tags
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [source_details[0].source_id]
  }
  timeouts { create = "10m" }
}
output "public_ip" { value = try(oci_core_instance.site[0].public_ip, null) }
output "instance_id" { value = try(oci_core_instance.site[0].id, null) }

variable "micro_count" {
  type    = number
  default = 0
  validation {
    condition     = contains([0, 1, 2], var.micro_count)
    error_message = "At most two free AMD Micro instances are allowed."
  }
}
variable "micro_availability_domain" {
  type    = string
  default = ""
}
data "oci_core_images" "amd_ubuntu" {
  count                    = var.micro_count > 0 ? 1 : 0
  compartment_id           = var.tenancy_ocid
  operating_system         = "Canonical Ubuntu"
  operating_system_version = "24.04"
  shape                    = "VM.Standard.E2.1.Micro"
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}
resource "oci_core_instance" "micro" {
  count               = var.micro_count
  compartment_id      = var.tenancy_ocid
  availability_domain = var.micro_availability_domain
  display_name        = "oracle-free-micro-${count.index + 1}"
  shape               = "VM.Standard.E2.1.Micro"
  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.amd_ubuntu[0].images[0].id
    boot_volume_size_in_gbs = 50
    boot_volume_vpus_per_gb = 10
  }
  create_vnic_details {
    subnet_id        = oci_core_subnet.site.id
    assign_public_ip = true
    hostname_label   = "oracle-micro-${count.index + 1}"
  }
  metadata      = { ssh_authorized_keys = trimspace(file(pathexpand(var.ssh_public_key_path))) }
  freeform_tags = local.tags
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [source_details[0].source_id]
  }
  timeouts { create = "10m" }
}
output "micro_instances" {
  value = [for instance in oci_core_instance.micro : { id = instance.id, public_ip = instance.public_ip }]
}
