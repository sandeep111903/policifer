# Cost-trap-free VPC: public subnet + free S3 Gateway endpoint ONLY.
# Deliberately NO NAT Gateway (~EUR 35/mo) and NO SSM interface endpoints (~EUR 24/mo).

resource "aws_vpc" "fdi" {
  cidr_block           = "10.42.0.0/16"
  enable_dns_hostnames = true
  enable_dns_support   = true
  tags                 = { Name = "fdi-${var.env_name}-vpc" }
}

resource "aws_internet_gateway" "fdi" {
  vpc_id = aws_vpc.fdi.id
  tags   = { Name = "fdi-${var.env_name}-igw" }
}

resource "aws_subnet" "public_a" {
  vpc_id                  = aws_vpc.fdi.id
  cidr_block              = "10.42.1.0/24"
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = true # Auto-assigned IPv4 billed ONLY while running (no Elastic IP)
  tags                    = { Name = "fdi-${var.env_name}-public-a" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.fdi.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.fdi.id
  }
  tags = { Name = "fdi-${var.env_name}-public-rt" }
}

resource "aws_route_table_association" "public_a" {
  subnet_id      = aws_subnet.public_a.id
  route_table_id = aws_route_table.public.id
}

# Free Gateway VPC Endpoint for S3 (zero hourly fee, zero NAT needed)
resource "aws_vpc_endpoint" "s3_gateway" {
  vpc_id            = aws_vpc.fdi.id
  service_name      = "com.amazonaws.${var.aws_region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.public.id]
  tags              = { Name = "fdi-${var.env_name}-s3-gw-ep" }
}

# Edge Security Group: ONLY HTTPS 443 (+ HTTP 80 for ACME HTTP-01). ZERO SSH 22 or Postgres 5432!
resource "aws_security_group" "fdi_host" {
  name        = "fdi-${var.env_name}-host-sg"
  description = "FDI MVP-1 host: TLS 443 + ACME 80 ingress only; zero SSH/Postgres exposure"
  vpc_id      = aws_vpc.fdi.id

  ingress {
    description = "HTTPS (Caddy TLS 1.3)"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    description = "HTTP (ACME Lets Encrypt redirect to 443)"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    description = "Outbound HTTPS (Modal AI, AWS SSM/ECR/S3, Cloudflare, webhooks)"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    description = "Outbound HTTP (OS package repos only)"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = { Name = "fdi-${var.env_name}-host-sg" }
}
