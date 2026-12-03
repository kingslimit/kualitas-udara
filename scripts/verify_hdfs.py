from pyspark.sql import SparkSession

HDFS_DIR = "hdfs://namenode:9000/user/king/airquality/raw"

spark = SparkSession.builder.appName("AirQuality-Verify").getOrCreate()
spark.sparkContext.setLogLevel("WARN")

meas = (spark.read.option("header", True).option("inferSchema", True)
        .csv(f"{HDFS_DIR}/openaq_nyc_measurements.csv"))
print("=== MEASUREMENTS ===")
meas.printSchema()
print("Jumlah baris:", meas.count())
meas.show(5, truncate=False)
print("Baris per parameter:")
meas.groupBy("parameter").count().orderBy("count", ascending=False).show()
print("Jumlah lokasi (location_id):", meas.select("location_id").distinct().count())

locs = (spark.read.option("header", True).option("inferSchema", True)
        .csv(f"{HDFS_DIR}/openaq_nyc_locations.csv"))
print("=== LOCATIONS ===")
locs.printSchema()
print("Jumlah lokasi:", locs.count())
locs.select("location_id", "name", "provider", "datetime_first", "datetime_last", "parameters").show(10, truncate=False)

spark.stop()