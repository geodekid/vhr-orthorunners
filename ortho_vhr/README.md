# VHR Orthorunners

Versi 1.0.0 untuk QGIS 3.x mulai versi 3.34. Plugin memakai GDAL dan Python bawaan QGIS.

## Instalasi

1. Di QGIS buka **Plugins → Manage and Install Plugins → Install from ZIP**.
2. Pilih ZIP plugin, lalu klik **Install Plugin**.
3. Klik **Proyek VHR Orthorunners** pada toolbar Raster, atau buka **Raster → VHR Orthorunners → Proyek VHR Orthorunners**.

## Panel proyek

- **Bahasa.** Pilih Bahasa Indonesia atau English saat pertama membuka panel. Ganti sewaktu-waktu melalui **Opsi**. Panduan dan laporan proyek yang baru mengikuti bahasa aktif.
- **Ukuran piksel dalam meter.** Pilih CRS ortho terproyeksi yang memakai meter. Jika belum ada CRS yang sesuai, plugin menyarankan UTM dari lokasi RPC scene pertama. Periksa zona untuk seluruh proyek. Gunakan 0 untuk ukuran piksel otomatis.

- **Band produk tunggal.** Pada **3 Produk**, klik **Ekspor dan susun band**, pilih hasil ortho atau fusi, lalu atur urutan band dan nama GeoTIFF. Pilih merah, hijau, dan biru sesuai metadata produk.
- **Penyeragaman band antarscene.** Pada **3 Produk**, klik **Siapkan band untuk mosaik** untuk setiap produk yang ingin diseragamkan. Contohnya, pilih `1,2,3` untuk Pleiades dan `3,2,1` untuk Jilin jika susunan tersebut menghasilkan RGB pada masing-masing produk. Hasil pilihan tahap ini dipakai otomatis saat membuat cutline dan mosaik. Jika cutline sudah dibuat sebelum mengganti raster sumber, buat cutline untuk set sumber terbaru. Kosongkan **Urutan band ekspor** di tahap Mosaik untuk mempertahankan susunan yang telah disiapkan.

- **Clip dari SHP.** Pada **Produk**, pilih shapefile poligon dengan CRS yang diketahui. Semua fitur poligon digabung untuk membentuk area ortho, termasuk bagian terpisah dan lubang. Gunakan **Gambar / lihat area clip** untuk meninjau area dan titik survei.
- **Reshape sambungan.** Buka **Reshape · MS** atau **Reshape · PAN**. Klik awal pada garis sian bersama, sketsa jalur baru, dan klik akhir pada garis yang sama. Klik kanan untuk menerapkan perubahan pada kedua poligon. PAN memuat preview sesuai area pandang ketika diperbesar. Klik **Simpan cutline** untuk menerapkan edit ke GeoPackage.
- **Nama keluaran dan laporan.** Isi nama per produk ketika memulai ortho atau fusi. Tentukan nama file saat menyimpan tie point, cutline, preview, mosaik, atau ekspor ulang. Di tab **Proyek**, **Simpan laporan proyek** menghasilkan HTML berisi peta sebaran GCP/ICP dan cutline, tabel observasi, dan rincian hasil ortho serta fusi.
- **Band sumber dan urutan RGB.** Gunakan **Lihat dan susun band mosaik** atau **Ekspor ulang band GeoTIFF**. Daftar menunjukkan nomor band fisik, deskripsi, dan interpretasi warna yang tersimpan. Pilih band keluaran dan atur posisinya dengan **Naik** atau **Turun**. Jika metadata kosong, identitas spektral perlu dipastikan dari spesifikasi sensor.

- **Sebaran GCP dan ICP.** Pada **Titik dan model**, klik **Sebaran GCP dan ICP** untuk memuat layer titik dari CSV pengamatan proyek. Titik ditampilkan pada koordinat survei.
- **Uji CE90 produk.** Pada tab yang sama, buka GeoTIFF hasil ortho, fusi, atau mosaik. Pilih ICP dan klik kembali objek pada GeoTIFF. Isi luas wilayah uji untuk melihat jumlah minimum ICP menurut Tabel 8 SNI 8202:2019. Laporan memuat selisih posisi, RMSE horizontal, dan CE90 = 1,5175 × RMSE horizontal. Estimasi CE90 pada laporan residual RPC berfungsi untuk pemeriksaan model sebelum pengukuran produk.
- **Blending dan urutan band.** Mosaik mencampur nilai piksel valid di dua sisi cutline untuk seluruh scene. Radius blending mengikuti piksel produk. Isi urutan seperti `3,2,1` jika band 3, 2, dan 1 adalah Red, Green, dan Blue pada produk Anda. Tiga band yang dipilih ditandai sebagai RGB dalam GeoTIFF. Gunakan **Ekspor ulang band GeoTIFF** untuk mengatur band pada produk yang sudah ada.

- **Piksel PAN dan MS.** Nilai mengikuti satuan CRS keluaran, misalnya meter untuk WGS 84 / UTM 48S. Isi 0 untuk otomatis.
- **Input manual GCP/ICP.** Pada **Titik dan model**, pilih scene lalu klik **Tandai PAN** atau **Tandai MS**. Impor daftar XYZ atau gunakan **Tambah titik XYZ**. Pilih GCP atau ICP, klik objek pada citra, dan simpan pengamatan sebagai CSV. Z menggunakan meter terhadap elipsoid WGS 84.
- **Gambar / lihat area clip.** Pada tab **Produk**, peta menampilkan perkiraan cakupan scene serta GCP hijau dan ICP magenta dari CSV pengamatan. Layer raster yang terlihat di kanvas QGIS menjadi latar peta. Klik sudut-sudut poligon, klik kanan untuk menutup, lalu pilih **Pakai area ini**. Ortorektifikasi PAN dan MS memakai poligon yang sama saat warp. GCP, ICP, dan tie point tetap mengikuti konfigurasi model. Pilih **Gunakan area penuh** untuk menghapus klip.

1. **Proyek.** Pilih folder hasil, DEM beserta acuan tinggi, dan CRS keluaran. Daftarkan citra PAN, MS, dan RPC masing-masing untuk setiap scene. Hasil dari tombol **Mosaik DEM** otomatis dipilih sebagai DEM proyek.
2. **Titik dan model.** Masukkan daftar survei `id,x,y,z` dan pilih CRS survei. Gunakan **Tandai PAN** atau **Tandai MS** untuk mengukur piksel dan memilih peran GCP/ICP. Untuk scene bertampalan, cari tie point otomatis atau buka CSV yang memakai file sumber yang sama. Tinjau sebaran, lalu jalankan **Hitung model blok**. Hitung ulang model setelah mengubah input atau membuka ulang proyek.
3. **Produk.** Jalankan ortho PAN dan MS dengan RPC masing-masing. Pansharpen Weighted Brovey memakai ortho PAN dan MS dari scene yang sama. Gunakan ukuran piksel PAN yang lebih kecil daripada MS. Laporan TXT per ortho yang memiliki titik ditulis di folder hasil dengan RMSE GCP dan ICP terpisah.
4. **Mosaik.** Centang scene yang akan digabungkan. Buat cutline GeoPackage, tinjau preview, dan edit poligon cutline di QGIS. Simpan hasil edit sebelum ekspor GeoTIFF. Untuk dua scene, opsi beda piksel minimum mencari jalur pada overlap. Untuk lebih banyak scene atau bila jalur gagal ditemukan, pembagian area memakai jarak terhadap pusat scene. Atribut `method` menunjukkan metode cutline yang digunakan. Opsi penyeimbangan warna mengestimasi pengali intensitas tiap band dari sampel overlap, dengan scene pertama sebagai rujukan pada tiap kelompok yang bertampalan.

Simpan proyek JSON untuk membuka kembali daftar scene, input, dan hasil. Tinggi GCP mengikuti elipsoid WGS 84. Mode tanpa GCP tetap dapat melaporkan baris ICP dari CSV campuran. Koreksi blok memakai translasi kolom/baris RPC, dengan scene ber-GCP sebagai referensi tetap. Untuk setiap kelompok scene yang terhubung tanpa GCP, satu scene menjadi referensi relatif. Koreksi komponen referensi dapat diteruskan ke PAN/MS pasangannya melalui kedua RPC dan DEM bila komponen pasangan tidak memiliki GCP sendiri dan pergeseran cukup konsisten di area sampel.

## Menyiapkan produk

| Sensor | Input yang bisa dicoba |
| --- | --- |
| Pléiades | Pilih DIM_*.XML untuk komponen PAN atau MS. Simpan XML RPC dan tile TIFF/JP2 dalam struktur folder aslinya agar GDAL mengaitkannya. |
| Jilin | Pilih TIFF/JP2. Jika RPC tidak terbaca otomatis, pilih RPB atau RPC TXT yang cocok dengan citra. |
| SuperView | Pilih raster dengan RPC yang terbaca oleh GDAL atau sertakan RPB/RPC TXT. |
| SuperView Neo | Gunakan alur RPC yang sama jika paket produk mempunyai model RPC00B yang sesuai. Tata letak paket vendor perlu diperiksa dari sampel produk. |

File RPB/TXT eksplisit menggantikan RPC yang terbaca otomatis. Gunakan file pendamping untuk raster, komponen dan cakupan piksel yang persis sama. Jika RPC berlaku untuk satu scene utuh, buka scene utuh melalui metadata produk. Jangan pasangkan RPC satu scene langsung ke tile, citra hasil crop atau citra yang sudah diubah ukurannya. Paket yang menyediakan RPC hanya dalam XML vendor memerlukan dukungan driver atau adaptor yang sesuai.

## Menjalankan orthorektifikasi satu citra dari menu Raster

1. Tentukan raster atau DIMAP, RPC tambahan bila perlu, dan DEM satu band yang mencakup seluruh scene. Gunakan produk geometri sensor yang masih membutuhkan orthorektifikasi.
2. Pastikan datum vertikal DEM sesuai. Centang opsi elipsoid hanya jika tinggi DEM sudah mengacu pada elipsoid WGS 84. Untuk DEM ortometrik, gunakan CRS vertikal eksplisit dengan grid geoid yang sesuai pada instalasi PROJ, atau konversi tinggi DEM ke elipsoid sebelum digunakan. Periksa metadata distribusi DEMNAS sebelum memilih opsi.
3. Pilih CRS keluaran, misalnya WGS 84 / UTM zona lokasi citra. Ukuran piksel mengikuti satuan CRS. Nilai otomatis mengikuti estimasi GDAL. Untuk produk utama, masukkan GSD produk sebagai ukuran piksel bila sesuai dengan kebutuhan.
4. Pilih Bilinear, Nearest neighbour untuk mempertahankan nilai sampel asli, atau Cubic. Tentukan nama GeoTIFF baru di folder lokal yang dapat ditulisi. Pada Linux dan macOS, gunakan volume yang mendukung hard link.
5. Klik **Jalankan**. Progres muncul di pengelola tugas QGIS. Hasil sukses ditambahkan ke proyek.

## Validasi

Periksa cakupan, tepi dan area tanpa data, serta pergeseran terhadap referensi yang akurasinya diketahui. Gunakan titik cek independen untuk menilai akurasi horizontal sebelum hasil dipakai untuk pemetaan operasional. Kesesuaian setiap paket vendor, khususnya SuperView Neo, perlu dikonfirmasi dari data asli.

Dokumentasi teknis: https://gdal.org/en/stable/programs/gdalwarp.html dan https://gdal.org/en/stable/drivers/raster/dimap.html

## Pilihan dengan GCP

1. Ukur titik pada citra sumber yang akan di-ortho. Siapkan CSV UTF-8 dengan pemisah koma dan tanda titik desimal. Header wajib tersedia di `contoh_gcp.csv`. Kolom `pixel` dan `line` diukur dari pusat piksel kiri atas (0,0), arah kolom ke kanan, arah baris ke bawah. Nilai pecahan diperbolehkan.
2. Isi longitude dan latitude dalam derajat geografis WGS 84 serta height_m dalam meter terhadap elipsoid WGS 84. Jika data menggunakan UTM atau tinggi ortometrik, konversikan dahulu. Untuk PAN dan MS, ukur koordinat piksel pada masing-masing raster sumber.
3. Pada formulir awal pilih **Dengan GCP** dan masukkan CSV bersama citra, RPC dan DEM. Plugin memproyeksikan titik tanah ke citra melalui RPC, menghitung rata-rata selisih piksel dan menambahkan koreksi kolom serta baris ke RPC sementara.
4. GDAL memakai RPC yang disesuaikan bersama DEM untuk membuat GeoTIFF. Parameter koreksi, jumlah GCP dan RMSE fitting sebelum/sesudah dalam piksel tersimpan pada metadata GeoTIFF. Satu titik cukup untuk menghitung translasi. Gunakan beberapa titik tersebar untuk memeriksa konsistensi. RMSE fitting merangkum titik yang dipakai dalam koreksi. Lakukan uji ketelitian horizontal dengan ICP independen.
5. Pilih **Tanpa GCP** untuk menjalankan ortho dengan RPC asli dan DEM. CSV diabaikan dalam mode ini, sehingga kedua hasil bisa dibandingkan menggunakan nama GeoTIFF berbeda.

CSV contoh hanya memperlihatkan struktur kolom. Ganti seluruh baris data dengan hasil pengukuran pada scene Anda.

### Tandai titik langsung pada citra (toolbar)

Buka ikon plugin pada toolbar Raster. Pilih citra sumber/DIMAP dan RPC pendamping jika perlu, lalu pilih mode **Dengan GCP** → **Tandai GCP pada citra**. Pilih **Impor daftar XYZ** dan gunakan daftar dengan empat kolom berurutan: ID, X, Y, Z. Gunakan koma pada file CSV atau tab/spasi pada TXT. Header opsional: ID, X, Y, Z. CRS awal menggunakan WGS 84 / UTM 48S (EPSG:32748) dan dapat diganti.

Pilih ID dari daftar, perbesar objek, lalu klik posisi yang sama dengan titik survei. Gunakan **Geser** untuk navigasi dan **Tandai dengan klik** untuk kembali memilih piksel. Hanya titik yang diberi tanda ikut tersimpan. Tetapkan setiap pengamatan sebagai GCP atau ICP sebelum menyimpan.

Pastikan Z merupakan tinggi elipsoid WGS 84 dalam meter, lalu klik **Simpan dan gunakan CSV**. Plugin mengonversi X/Y ke bujur/lintang dan mengisi file GCP pada formulir ortho. Pilih DEM dan setelan keluaran, kemudian jalankan. Untuk PAN dan MS, buat CSV dari klik pada raster masing-masing.

### Sebaran, residual, dan pendekatan lokasi

Titik yang sudah diklik tetap terlihat dengan label ID. Titik aktif berwarna kuning. Klik **Sebaran GCP** untuk melihat semua GCP yang sudah ditandai.

Setelah CRS dan tinggi elipsoid dikonfirmasi, tabel menghitung residual setiap klik menggunakan translasi yang sama dengan mode ortho. Residual piksel adalah selisih pengukuran terhadap RPC terkoreksi. Residual meter dihitung melalui proyeksi balik pada tinggi elipsoid setiap GCP dan jarak horizontal geodesik. RMSE fitting dihitung dari GCP aktif. Satu GCP dapat menghasilkan residual nol secara matematis. Gunakan ICP independen untuk uji akurasi.

Setelah GCP pertama, pemilihan ID berikutnya memusatkan tampilan pada prediksi RPC dengan koreksi dari GCP yang sudah diukur. Perkiraan tersebut tidak dicatat sebagai observasi. Klik objek yang benar untuk menyimpan titik. Jika prediksi di luar raster, tampilan tidak dipindahkan.

### Pansharpen dari toolbar Raster

**Ortho lalu fusi:** jalankan RPC + DEM pada PAN dan MS masing-masing. Pilih hasil ortho pada tombol **Pansharpen PAN dan multispektral**. Gunakan CRS yang sama dan pasangan yang telah selaras. GDAL Weighted Brovey menggabungkan area tumpang tindih dengan bobot sama untuk band MS.

**Fusi lalu ortho:** hanya gunakan pasangan yang telah dikoregistrasi vendor dengan cakupan yang sama. Perbedaan kecil dimensi PAN/MS akibat pembulatan tepi dapat diterima tanpa peregangan berbeda pada sumbu X dan Y. Pilih mode **Fusi geometri sensor untuk ortho berikutnya**. Hasil berada di grid asli PAN dan membawa RPC PAN. Pilih hasil itu di dialog ortho bersama DEM dan GCP opsional. Gunakan GCP yang ditandai pada grid fusi/PAN tersebut. Plugin tidak memvalidasi bahwa dua objek pada citra mentah benar-benar bertumpuk, sehingga konfirmasi keselarasan pasangan terlebih dahulu.

Mode Dengan GCP saat ini memakai penyesuaian translasi RPC per citra. Untuk bundle adjustment multi-scene diperlukan model setiap citra dan pengukuran tie point antarcitra. Perekaman tie point dan optimisasi bundle belum tersedia.

### GCP, ICP, dan laporan residual

Pilih peran dari kotak **GCP / ICP** di samping daftar ID. GCP dipakai untuk koreksi translasi. ICP dinilai memakai model hasil koreksi tersebut. CSV hasil klik menyimpan peran pada kolom opsional `role`. File versi lama tanpa kolom itu tetap dibaca sebagai GCP. Jika seluruh titik berperan ICP, RPC asli dipakai tanpa translasi.

Pilih satuan laporan pada **Laporan residual TXT**. Sesudah ortho, file `<nama_ortho>_residual.txt` disimpan di folder GeoTIFF. Laporan memuat residual per titik, jumlah titik valid, dan RMSE terpisah untuk GCP dan ICP. Pengukuran ini mengevaluasi model RPC pada koordinat piksel sumber dan tinggi survei. Untuk mengevaluasi produk GeoTIFF secara langsung, ukur ICP kembali pada raster keluaran.

### Antrean ortho beberapa scene

Pilih **Raster → VHR Orthorunners → Ortho beberapa scene**, lalu **Tambah scene** untuk menyiapkan tiap pekerjaan. Setiap scene memiliki pengaturan RPC, DEM, GCP/ICP, laporan, dan GeoTIFF sendiri. Antrean menjalankan scene satu per satu. Scene yang gagal dipisahkan dalam ringkasan dan scene lain tetap bisa diproses. Antrean ortho menjalankan scene secara independen. Gunakan Buat Tie Point Otomatis untuk mencocokkan scene yang bertampalan.

### Tie point otomatis

Pada toolbar Raster, klik **Ortho beberapa scene dan tie point**. Tambahkan dua atau lebih citra sumber berbeda lewat **Tambah scene**. Setiap masukan menggunakan pengaturan RPC/DEM dan GCP opsional masing-masing. Dialog penyiapan scene saat ini memakai formulir ortho yang sama dan meminta nama keluaran GeoTIFF. Matching hanya memakai input scene dan tidak membuat GeoTIFF.

Klik **Buat Tie Point Otomatis** untuk menyimpan pasangan yang ditemukan ke CSV. Plugin membuat pratinjau band pertama di area tumpang tindih, menggunakan RPC + DEM dan koreksi GCP jika ada, lalu mencocokkan patch dengan korelasi ternormalisasi. Pencocokan bolak-balik, ambiguitas puncak, dan konsistensi perpindahan dipakai untuk menyaring temuan. Titik keluaran dinyatakan dalam posisi piksel sumber dengan pusat kiri atas (0,0). Koordinat geografis kedua observasi, korelasi, dan ukuran piksel pratinjau juga disimpan.

Gunakan pasangan scene yang menampilkan tekstur sebanding, idealnya PAN dengan PAN. Radius pencarian memakai piksel pratinjau yang bisa lebih kasar daripada piksel sumber. Tinjau pasangan sebelum penyesuaian bersama: versi ini menghasilkan pasangan tie point, tanpa menggabungkan track lintas lebih dari dua scene atau menjalankan bundle adjustment.

### Dimensi PAN dan MS mentah

Komponen DIM PAN dan MS dapat memiliki selisih beberapa piksel di batas scene. Untuk rasio yang sedikit berbeda, plugin mencoba memperkirakan grid MS dengan RPC PAN dan MS jika keduanya tersedia. Bila tidak dapat digunakan dan selisih dimensi cukup kecil, plugin memakai satu skala untuk kedua sumbu dengan titik asal kiri atas yang sama. Konfirmasikan bahwa PAN dan MS memang satu pasangan yang telah dikoregistrasi sebelum memakai mode ini. Hasil tetap mengikuti dimensi dan RPC PAN. Metadata `PANSHARP_NATIVE_ALIGNMENT` mencatat cara grid ditentukan. Bila ditolak, pesan menampilkan dimensi dan rasio aktual sehingga pasangan bisa diperiksa.

### Fusi raw, kecerahan, dan CRS hasil

Untuk PAN/MS mentah yang masing-masing punya RPC, mode **Ortho PAN dan MS mentah → fusi (RPC + DEM)** mengorthorektifikasi PAN dan MS terlebih dahulu ke CRS yang Anda pilih, lalu melakukan pansharpen. Mode ini dapat menangani pasangan yang memakai grid sensor berbeda. Pilih DIMAP masing-masing komponen untuk Pléiades. Untuk produk yang menyertakan sidecar, gunakan RPC PAN dan RPC MS yang sesuai. GeoTIFF akhir berkoordinat peta.

Mode **Fusi geometri sensor untuk ortho berikutnya** tetap menghasilkan raster dalam geometri sensor dan menyimpan RPC PAN. Proses ortho berikutnya diperlukan untuk koordinat peta. Gunakan mode itu jika pasangan sudah teregistrasi pada grid sensor, dengan geometri dan cakupan yang mendukung registrasi satu scene.

Opsi **Seimbangkan kecerahan PAN terhadap intensitas MS** aktif secara bawaan. Plugin menyesuaikan gain PAN berdasarkan median rasio intensitas pada area overlap, lalu menjalankan Weighted Brovey. Faktor gain dicatat pada metadata GeoTIFF. Ini menangani perbedaan intensitas global dan tetap menyisakan kemungkinan pergeseran warna lokal.

### Mosaik DEM

Klik **Mosaik DEM** pada toolbar Raster atau menu **Raster → VHR Orthorunners**. Pilih beberapa tile dan nama GeoTIFF keluaran. Gunakan tile satu band dengan CRS dan datum tinggi yang sama. Plugin mempertahankan CRS, memakai resolusi tile terhalus, dan mempertahankan celah sebagai NoData. Jika ada piksel valid yang bertumpuk, tile terakhir dalam daftar diprioritaskan. Pilih hasil mosaik pada kolom DEM saat ortho atau fusi otomatis.

### Preset DEMNAS dan fusi tanpa DEM

Untuk tile DEMNAS BIG, aktifkan preset di menu **Mosaik DEM**. Preset menetapkan WGS 84 + EGM2008 bila CRS hilang atau hanya EPSG:4326, dan menulis NoData keluaran -32767. CRS horizontal tidak mengubah tinggi ortometrik menjadi elipsoid. Saat memakai mosaik ini untuk ortho, biarkan opsi tinggi elipsoid tidak aktif dan pastikan PROJ dapat mengakses grid EGM2008.

Untuk fusi sebelum orthorektifikasi, pilih **Fusi tanpa DEM (grid PAN untuk ortho berikutnya)**. Bila grid yang berbeda tidak bisa dipadankan dari dimensi dan registrasi sederhana, plugin meregistrasikan MS ke grid PAN melalui RPC keduanya dan transformasi TPS pada tinggi referensi RPC. Ini merupakan registrasi pada tinggi tetap. Perbedaan relief/paralaks dapat terlihat pada hasil fusi. Hasil menyimpan RPC PAN untuk orthorektifikasi RPC + DEM berikutnya.

Mode **Ortho PAN dan MS mentah → fusi (RPC + DEM)** sudah menghasilkan ortho dengan koreksi relief memakai DEM. GeoTIFF hasil mode itu siap dipakai pada CRS keluaran.

Dalam mode fusi tanpa DEM, plugin membuka <nama>_preview_rpc.vrt di QGIS. VRT memakai RPC PAN dan HEIGHT_OFF sebagai tinggi tetap untuk tinjauan posisi. Simpan VRT bersama GeoTIFF sumbernya. Untuk ortho dengan DEM/GCP, pilih GeoTIFF fusi mentah yang ber-RPC.

Pansharpen menghitung penyesuaian kecerahan dari jendela sampel di area overlap. Buka panel Log Messages tab VHR Orthorunners untuk melihat tahap terakhir per scene. Tahap pratinjau RPC dijalankan setelah GeoTIFF hasil fusi tersimpan.

### Parameter tie point

Atur radius dan Parameter matching pada menu Ortho beberapa scene. Parameter default: radius 24 px pratinjau, kernel 15 px, korelasi 75%, selisih kandidat 4%, 5–40 titik per pasangan dan pratinjau maksimal 1600 px. Untuk overlap sempit, algoritme memotong jendela pencarian di tepi. Pesan kegagalan memisahkan kandidat, skor yang lolos, pencocokan balik, dan hasil akhir. CSV tetap berisi pengamatan piksel sumber; tinjau sebelum penyesuaian geometri.
