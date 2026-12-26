plugins { id("com.android.application") version "9.5.3" }

// Your own address and key are never in this folder, because the repository is public. See README.md.
val server = (findProperty("thuisbios.server") as String? ?: "https://thuisbios.example.com").trimEnd('/')
val keyFile = findProperty("thuisbios.key") as String?
// 10.0.2.2 is the computer that an emulator runs on
require(server.startsWith("https://") || server.startsWith("http://10.0.2.2:")) { "thuisbios.server must start with https://" }

android {
    namespace = "nl.thuisbios.app"
    compileSdk = 36
    defaultConfig {
        applicationId = "nl.thuisbios.app"
        minSdk = 26
        targetSdk = 36
        versionCode = 6
        versionName = "1.5"
        (findProperty("thuisbios.pretend") as String?)?.let { versionCode = it.toInt(); versionName = "$it.0" }      // for test/phone.py
        buildConfigField("String", "SERVER", "\"$server\"")
        manifestPlaceholders["host"] = server.substringAfter("://").substringBefore("/").substringBefore(":")
            .let { if (it == "10.0.2.2") "thuisbios.example.com" else it }      // Android only links names to an app, not numbers
    }
    buildFeatures { buildConfig = true }
    signingConfigs {
        if (keyFile != null) create("own") {
            storeFile = file(keyFile)
            storePassword = System.getenv("THUISBIOS_KEY_PASSWORD")
            keyAlias = "thuisbios"
            keyPassword = System.getenv("THUISBIOS_KEY_PASSWORD")
        }
    }
    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "keep.pro")
            signingConfig = signingConfigs.findByName("own")
            buildConfigField("boolean", "TESTING", "false")
        }
        debug { buildConfigField("boolean", "TESTING", "true") }
        // the same as release, but a computer can look into the pages; for test/phone.py
        create("tryout") {
            initWith(getByName("release"))
            signingConfig = signingConfigs.getByName("debug")
            buildConfigField("boolean", "TESTING", "true")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

dependencies {
    implementation("org.unifiedpush.android:connector:3.3.6")
    implementation("org.unifiedpush.android:embedded-fcm-distributor:3.1.0")
    testImplementation("junit:junit:4.13.2")
}
