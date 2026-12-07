FROM postgres:16
# hypopg: hypothetical indexes; pg_stat_statements: workload statistics (both from the PGDG repo)
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-16-hypopg \
 && rm -rf /var/lib/apt/lists/*
COPY init.sql /docker-entrypoint-initdb.d/10-init.sql
CMD ["postgres", "-c", "shared_preload_libraries=pg_stat_statements", "-c", "pg_stat_statements.track=all", "-c", "track_io_timing=on", "-c", "work_mem=4MB", "-c", "max_parallel_workers_per_gather=0"]
