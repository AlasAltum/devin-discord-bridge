data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  create_network = !var.use_existing_vpc
  create_nat     = local.create_network && var.enable_nat_gateway
  azs            = slice(data.aws_availability_zones.available.names, 0, var.az_count)
}

# --- Existing network (use_existing_vpc = true): nothing is created, the VPC and subnets are read. ---

data "aws_vpc" "existing" {
  count = var.use_existing_vpc ? 1 : 0
  id    = var.existing_vpc_id
}

data "aws_subnet" "existing" {
  for_each = var.use_existing_vpc ? toset(var.existing_subnet_ids) : toset([])
  id       = each.value

  lifecycle {
    postcondition {
      condition     = self.vpc_id == var.existing_vpc_id
      error_message = "Subnet ${each.value} is not in the VPC ${var.existing_vpc_id}."
    }
  }
}

# --- New network (use_existing_vpc = false) ---
# Default: public subnets only, tasks get a public IPv4 address and no inbound rule exists.
# With enable_nat_gateway = true: private subnets for the tasks and a NAT gateway for their outbound traffic.

resource "aws_vpc" "this" {
  count                = local.create_network ? 1 : 0
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = { Name = var.name_prefix }
}

resource "aws_internet_gateway" "this" {
  count  = local.create_network ? 1 : 0
  vpc_id = aws_vpc.this[0].id

  tags = { Name = var.name_prefix }
}

resource "aws_subnet" "public" {
  count = local.create_network ? var.az_count : 0

  vpc_id                  = aws_vpc.this[0].id
  availability_zone       = local.azs[count.index]
  cidr_block              = cidrsubnet(var.vpc_cidr, 8, count.index)
  map_public_ip_on_launch = true

  tags = { Name = "${var.name_prefix}-public-${local.azs[count.index]}" }
}

resource "aws_subnet" "private" {
  count = local.create_nat ? var.az_count : 0

  vpc_id            = aws_vpc.this[0].id
  availability_zone = local.azs[count.index]
  cidr_block        = cidrsubnet(var.vpc_cidr, 8, 100 + count.index)

  tags = { Name = "${var.name_prefix}-private-${local.azs[count.index]}" }
}

# Cost/availability trade-off: one NAT gateway (one EIP) in the first public
# subnet serves every private subnet. This is the cheapest option; if that AZ
# fails, outbound IPv4 traffic from the other AZs fails too. Use one NAT per AZ
# if that matters more than the extra hourly cost.
resource "aws_eip" "nat" {
  count  = local.create_nat ? 1 : 0
  domain = "vpc"

  tags = { Name = "${var.name_prefix}-nat" }
}

resource "aws_nat_gateway" "this" {
  count         = local.create_nat ? 1 : 0
  allocation_id = aws_eip.nat[0].id
  subnet_id     = aws_subnet.public[0].id

  tags = { Name = var.name_prefix }

  depends_on = [aws_internet_gateway.this]
}

resource "aws_route_table" "public" {
  count  = local.create_network ? 1 : 0
  vpc_id = aws_vpc.this[0].id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this[0].id
  }

  tags = { Name = "${var.name_prefix}-public" }
}

resource "aws_route_table" "private" {
  count  = local.create_nat ? 1 : 0
  vpc_id = aws_vpc.this[0].id

  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.this[0].id
  }

  tags = { Name = "${var.name_prefix}-private" }
}

resource "aws_route_table_association" "public" {
  count = local.create_network ? var.az_count : 0

  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public[0].id
}

resource "aws_route_table_association" "private" {
  count = local.create_nat ? var.az_count : 0

  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private[0].id
}

locals {
  vpc_id = var.use_existing_vpc ? data.aws_vpc.existing[0].id : aws_vpc.this[0].id
  task_subnet_ids = (
    var.use_existing_vpc ? [for s in data.aws_subnet.existing : s.id] :
    var.enable_nat_gateway ? aws_subnet.private[*].id : aws_subnet.public[*].id
  )
  # A task in a public subnet needs a public IPv4 address to reach the internet.
  task_public_ip = var.use_existing_vpc ? var.assign_public_ip : !var.enable_nat_gateway
  nat_public_ip  = local.create_nat ? aws_eip.nat[0].public_ip : null
}
