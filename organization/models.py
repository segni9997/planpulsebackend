from django.db import models


class Tenant(models.Model):
    """A bureau or agency using the workspace."""

    name = models.CharField(max_length=160)
    slug = models.SlugField(max_length=80, unique=True)
    locale = models.CharField(max_length=8, default="en")
    timezone = models.CharField(max_length=64, default="Africa/Addis_Ababa")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class SubCity(models.Model):
    """The SaaS container above clusters.

    A sub-city is the unit a contract, a plan and a team belong to: every
    cluster belongs to exactly one sub-city. Onboarding a new sub-city is
    therefore one row plus its own clusters — the schema, the code and the
    screens stay the same, which is what makes the product runnable per
    sub-city as a subscription.
    """

    COLORS = [
        ("blue", "Blue"),
        ("teal", "Teal"),
        ("amber", "Amber"),
        ("violet", "Violet"),
        ("rose", "Rose"),
    ]

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="subcities")
    name = models.CharField(max_length=120)
    name_am = models.CharField(max_length=120, blank=True)
    code = models.CharField(max_length=32)
    color = models.CharField(max_length=12, choices=COLORS, default="blue")
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name_plural = "sub-cities"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="unique_subcity_name_per_tenant"),
            models.UniqueConstraint(fields=["tenant", "code"], name="unique_subcity_code_per_tenant"),
        ]

    def __str__(self) -> str:
        return self.name


class Cluster(models.Model):
    """A thematic grouping of offices (finance, social development, ...)."""

    COLORS = [("teal", "Teal"), ("blue", "Blue"), ("amber", "Amber"), ("violet", "Violet")]

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="clusters")
    subcity = models.ForeignKey(SubCity, on_delete=models.PROTECT, related_name="clusters")
    name = models.CharField(max_length=120)
    name_am = models.CharField(max_length=120, blank=True)
    color = models.CharField(max_length=12, choices=COLORS, default="teal")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]
        constraints = [
            models.UniqueConstraint(fields=["subcity", "name"], name="unique_cluster_name_per_subcity"),
        ]

    def __str__(self) -> str:
        return self.name


class Office(models.Model):
    """A reporting office inside a cluster."""

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="offices")
    cluster = models.ForeignKey(Cluster, on_delete=models.PROTECT, related_name="offices")
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=120)
    name_am = models.CharField(max_length=120, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["cluster__sort_order", "name"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="unique_office_code_per_tenant"),
        ]

    def __str__(self) -> str:
        return self.name


class Woreda(models.Model):
    """A sub-unit (Woreda) belonging to a single Office."""

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="woredas")
    office = models.ForeignKey(Office, on_delete=models.CASCADE, related_name="woredas")
    code = models.CharField(max_length=32, blank=True, default="")
    name = models.CharField(max_length=120)
    name_am = models.CharField(max_length=120, blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["office__name", "name"]
        constraints = [
            models.UniqueConstraint(fields=["office", "name"], name="unique_woreda_name_per_office"),
        ]
        indexes = [
            models.Index(fields=["office"], name="org_woreda_office_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.office.name})"
