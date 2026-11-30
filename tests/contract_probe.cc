// Test-only observations. No production file is changed.
#include <bits/stdc++.h>
#include "buffer_pool.h"
#include "catalog.h"
#include "cost_model.h"
#include "disk_manager.h"
#include "estimator.h"
#include "executor.h"
#include "heap_scan.h"
#include "help_me_god.h"
#include "operators/sequential_operator.h"
#include "operators/sort_operator.h"
#include "statistics_collector.h"
#include "switcher.h"
// The probe alone uses -fno-access-control for read-only partition observations.
// Do not rewrite class definitions with a private/public preprocessor macro.
#include "operators/hash_join_operator.h"
#include <json/json.h>

using vql::storage::BufferPool;
namespace page = vql::storage::help_me_god;
using Pins = std::map<std::pair<std::size_t, std::size_t>, std::size_t>;
static std::map<BufferPool *, Pins> pins;
static std::map<BufferPool *, std::size_t> peaks;
static std::size_t initial_runs = 0, merged_runs = 0;

extern "C" Page &real_fetch(BufferPool *, std::size_t, std::size_t)
    asm("__real__ZN3vql7storage10BufferPool10fetch_pageEmm");
extern "C" Page &wrapped_fetch(BufferPool *pool, std::size_t file, std::size_t id)
    asm("__wrap__ZN3vql7storage10BufferPool10fetch_pageEmm");
extern "C" Page &wrapped_fetch(BufferPool *pool, std::size_t file, std::size_t id) {
  Page &result = real_fetch(pool, file, id);
  ++pins[pool][{file, id}];
  peaks[pool] = std::max(peaks[pool], pins[pool].size());
  return result;
}
extern "C" void real_unpin(BufferPool *, std::size_t, std::size_t, bool)
    asm("__real__ZN3vql7storage10BufferPool10unpin_pageEmmb");
extern "C" void wrapped_unpin(BufferPool *pool, std::size_t file, std::size_t id, bool dirty)
    asm("__wrap__ZN3vql7storage10BufferPool10unpin_pageEmmb");
extern "C" void wrapped_unpin(BufferPool *pool, std::size_t file, std::size_t id, bool dirty) {
  real_unpin(pool, file, id, dirty);
  auto found = pins[pool].find({file, id});
  if (found != pins[pool].end() && --found->second == 0)
    pins[pool].erase(found);
}
extern "C" void sort_write_run() asm("_ZN3vql7algebra12SortOperator9write_runEmmm");
extern "C" void sort_write_merge() asm("_ZN3vql7algebra12SortOperator16write_merged_runESt4spanIKmLm18446744073709551615EE");
extern "C" void __cyg_profile_func_enter(void *function, void *) {
  if (function == reinterpret_cast<void *>(&sort_write_run)) ++initial_runs;
  if (function == reinterpret_cast<void *>(&sort_write_merge)) ++merged_runs;
}
extern "C" void __cyg_profile_func_exit(void *, void *) {}

static void require(bool value, const std::string &message) {
  if (!value) throw std::runtime_error(message);
}
template <class F> static std::string error(F action) {
  try { action(); } catch (const std::exception &e) { return e.what(); }
  throw std::runtime_error("Expected an error, but operation succeeded");
}
static Json::Value read_json(const std::string &path) {
  std::ifstream input(path);
  Json::Value result;
  input >> result;
  return result;
}
static Json::Value counter_json(const vql::algebra::Operator::Counter &c) {
  Json::Value result;
  result["tuples_out"] = Json::UInt64(c.tuples_out);
  result["comparisons"] = Json::UInt64(c.comparisons);
  result["page_reads"] = Json::UInt64(c.page_reads);
  result["page_writes"] = Json::UInt64(c.page_writes);
  return result;
}
static Json::Value logical_form(Json::Value node) {
  const auto op = node["op"].asString();
  if (op == "seqscan") node["op"] = "scan";
  if (op == "filter") node["op"] = "select";
  if (op == "hash_join" || op == "nested_loop_join" || op == "sort_merge_join") node["op"] = "join";
  for (const char *key : {"child", "left", "right"})
    if (node[key].isObject()) node[key] = logical_form(node[key]);
  return node;
}
static void estimate_rows(const Json::Value &node, std::vector<std::size_t> &rows) {
  rows.push_back(node["est_rows"].asUInt64());
  for (const char *key : {"child", "left", "right"})
    if (node[key].isObject()) estimate_rows(node[key], rows);
}
static Json::Value observe(const std::string &directory, std::size_t frames,
                           const Json::Value &plan, bool throw_callback) {
  BufferPool pool(frames, vql::storage::Policy::LRU);
  vql::storage::Catalog catalog(pool, directory);
  vql::query::StatisticsCollector stats(pool, catalog);
  Json::Value result;
  result["rows"] = Json::Value(Json::arrayValue);
  result["nodes"] = Json::Value(Json::arrayValue);
  std::vector<std::size_t> estimates;
  try {
    estimate_rows(vql::query::JsonPlanEstimator(catalog, stats).estimate(logical_form(plan)), estimates);
  } catch (const std::exception &e) { result["estimate_error"] = e.what(); }
  peaks[&pool] = pins[&pool].size();
  initial_runs = merged_runs = 0;
  auto before = pool.stats();
  std::optional<std::size_t> sort_key;
  std::optional<std::int32_t> previous_integer;
  bool sorted = true;
  try {
    auto trace = vql::query::Executor(pool, catalog).run(plan, [&](const auto &schema) {
      if (plan["op"] == "sort" && !plan["keys"].empty()) {
        const auto position = schema.index_of(plan["keys"][0][0].asString());
        if (schema[position].type.data_type() == vql::algebra::DataType::INT) sort_key = position;
      }
    }, [&](const auto &row) {
      if (throw_callback) throw std::runtime_error("test callback failure");
      // Keep only the previous key, not an unbounded measurement output bag.
      if (sort_key) {
        const auto current = std::get<std::int32_t>(row[*sort_key]);
        if (previous_integer) sorted = sorted && (plan["keys"][0][1] == "asc" ? *previous_integer <= current : *previous_integer >= current);
        previous_integer = current;
      }
    });
    if (sort_key) result["sorted_key_order"] = sorted;
    result["totals"] = counter_json(trace.totals);
    for (std::size_t i = 0; i < trace.nodes.size(); ++i) {
      const auto &entry = trace.nodes[i];
      auto item = counter_json(entry.counters);
      item["label"] = entry.label;
      item["depth"] = Json::UInt64(entry.depth);
      if (i < estimates.size()) item["estimated_rows"] = Json::UInt64(estimates[i]);
      result["nodes"].append(item);
    }
  } catch (const std::exception &e) { result["error"] = e.what(); }
  auto after = pool.stats();
  result["disk_reads"] = Json::UInt64(after.reads - before.reads);
  result["disk_writes"] = Json::UInt64(after.writes - before.writes);
  result["peak_pinned_pages"] = Json::UInt64(peaks[&pool]);
  result["remaining_pinned_pages"] = Json::UInt64(pins[&pool].size());
  result["initial_sort_runs"] = Json::UInt64(initial_runs);
  result["materialized_merge_calls"] = Json::UInt64(merged_runs);
  return result;
}
static std::vector<char> integer_record(std::int32_t n) {
  std::vector<char> record;
  for (unsigned shift = 0; shift < 32; shift += 8)
    record.push_back(static_cast<char>((static_cast<std::uint32_t>(n) >> shift) & 255));
  return record;
}
// An eight-page input stream for the sort-only worked example. A heap directory
// is not part of the handout's N data pages; this source pins one input page.
class TemporaryInput final : public vql::algebra::Operator {
public:
  TemporaryInput(BufferPool &pool, std::size_t file, vql::algebra::Schema schema)
      : pool_(pool), file_(file) { schema_ = std::move(schema); }
  const vql::algebra::Schema &schema() const override { return schema_; }
  Counter counters() const override { return counter_; }
  void open() override { reader_ = std::make_unique<vql::storage::TempFileReader>(pool_, file_); }
  void close() override { if (reader_) reader_->close(); reader_.reset(); }
  std::optional<vql::algebra::Tuple> next() override {
    const auto before = pool_.stats();
    auto record = reader_->next();
    counter_.page_reads += pool_.stats().reads - before.reads;
    counter_.page_writes += pool_.stats().writes - before.writes;
    if (!record) return std::nullopt;
    ++counter_.tuples_out;
    return vql::algebra::Tuple(schema_, *record);
  }
private:
  BufferPool &pool_;
  std::size_t file_;
  std::unique_ptr<vql::storage::TempFileReader> reader_;
};
static Json::Value unit(const std::string &name, const std::string &directory) {
  Json::Value result;
  if (name == "page") {
    Page p{};
    page::initialize(p, 7);
    require(page::free_space(p) == 4088, "empty page capacity");
    for (std::size_t size : {13, 20, 13}) page::insert(p, std::vector<char>(size, 'x'));
    require(page::slot_count(p) == 3 && page::read_u16(p, 6) == 4050 && page::free_space(p) == 4030,
            "M1 section 3.2 offsets");
    require(page::read_u16(p, 8) == 4083 && page::read_u16(p, 12) == 4063 && page::read_u16(p, 16) == 4050,
            "slot offsets");
    page::kill(p, 1);
    require(page::read_u16(p, 12) == 0 && page::read_u16(p, 14) == 0 && page::free_space(p) == 4030,
            "delete does not compact");
    result["dead_slot_error"] = error([&] { page::get(p, 1); });
    error([&] { page::kill(p, 1); });
    error([&] { page::get(p, 10); });
    require(page::insert(p, std::vector<char>(13, 'y')) == 3, "slot IDs cannot be reused");
    Page full{}; page::initialize(full, 1);
    for (int i = 0; i < 240; ++i) page::insert(full, std::vector<char>(13, 'a'));
    error([&] { page::insert(full, std::vector<char>(13, 'a')); });
    error([&] { page::insert(full, std::vector<char>(4089, 'a')); });
  } else if (name == "disk") {
    vql::storage::DiskManager disk(directory + "/disk.db");
    require(disk.allocate_page() == 0 && disk.num_pages() == 1, "page allocation");
    Page p{}; p[0] = 'v'; p[4095] = 'q'; disk.write_page(0, p);
    Page copy{}; disk.read_page(0, copy);
    require(copy == p && disk.read_counter() == 1 && disk.write_counter() == 1, "page I/O or counters");
    error([&] { disk.read_page(1, copy); });
    error([&] { disk.write_page(1, p); });
  } else if (name == "buffer") {
    for (auto policy : {vql::storage::Policy::LRU, vql::storage::Policy::CLOCK}) {
      BufferPool pool(2, policy);
      auto file = pool.open_file(directory + (policy == vql::storage::Policy::LRU ? "/lru.db" : "/clock.db"));
      for (int i = 0; i < 3; ++i) pool.new_page(file);
      pool.fetch_page(file, 0); pool.fetch_page(file, 1);
      error([&] { pool.fetch_page(file, 2); });
      pool.unpin_page(file, 0, true); pool.unpin_page(file, 1, false);
      error([&] { pool.unpin_page(file, 0, false); });
      pool.flush_all(); auto writes = pool.stats().writes; pool.flush_all();
      require(pool.stats().writes == writes, "flush must clear dirty state");
      require(pins[&pool].empty(), "buffer pins leaked");
      pins.erase(&pool); peaks.erase(&pool);
    }
  } else if (name == "new_page_fetch") {
    BufferPool pool(1, vql::storage::Policy::LRU);
    auto file = pool.open_file(directory + "/new.db");
    auto id = pool.new_page(file);
    const auto &zero = pool.fetch_page(file, id);
    require(std::all_of(zero.begin(), zero.end(), [](char c) { return c == 0; }), "new page is not zero-filled");
    // fetch_page owns the pin: a one-frame pool cannot replace this page yet.
    error([&] { pool.new_page(file); });
    require(pool.num_pages(file) == 1, "pinned-frame failure must not allocate a page");
    pool.unpin_page(file, id, false);
    pool.flush_all();
    require(pool.stats().writes == 1, "new page must be dirty");
    error([&] { pool.unpin_page(file, id, false); });
    require(pins[&pool].empty(), "new-page fetch pin leaked");
  } else if (name == "heap") {
    BufferPool pool(4, vql::storage::Policy::LRU);
    vql::storage::Catalog catalog(pool, directory);
    catalog.create_table("R", vql::algebra::Schema({{"a", vql::algebra::Type(vql::algebra::DataType::INT)}}));
    std::vector<vql::storage::RecordID> ids;
    for (int i = 0; i < 5000; ++i) ids.push_back(catalog.insert("R", integer_record(i)));
    catalog.flush();
    require(catalog.list_tables().size() == 1, "catalog list_tables");
    const auto info = catalog.get_table("R");
    require(info.first_page == 0 && info.num_tuples == 5000 && info.data_file == "R.db", "catalog metadata");
    catalog.set_statistics("R", std::vector<char>{'a', 'b', 'c'});
    require(catalog.get_statistics("R")->size() == 3, "catalog statistics payload");
    for (const auto &id : ids) {
      { auto view = catalog.get("R", id); require(view.bytes().size() == 4, "record width"); }
      catalog.kill("R", id);
    }
    result["dead_rid_error"] = error([&] { catalog.get("R", ids.front()); });
    vql::storage::HeapScan scan(pool, catalog.open_table("R"));
    peaks[&pool] = 0;
    require(!scan.next(), "all-deleted heap must be empty");
    require(peaks[&pool] <= 2 && pins[&pool].empty(), "scan pin bound or cleanup");
    require(catalog.get_table("R").num_tuples == 0, "catalog live tuple count");
    require(!catalog.get_statistics("R"), "deletion must invalidate statistics");
    catalog.flush();
    // Cross the exact 681-entry directory boundary with one record per page.
    BufferPool linked_pool(2, vql::storage::Policy::LRU);
    auto linked_file = linked_pool.open_file(directory + "/linked.db");
    linked_pool.new_page(linked_file);
    auto &first = linked_pool.fetch_page(linked_file, 0);
    page::initialize_directory(first, 0);
    linked_pool.unpin_page(linked_file, 0, true);
    vql::storage::HeapFile linked_heap(linked_pool, linked_file);
    for (int i = 0; i < 682; ++i) linked_heap.insert(std::vector<char>(4084, 'a'));
    const auto &directory_page = linked_pool.fetch_page(linked_file, 0);
    require(page::directory_entry_count(directory_page) == 681 && page::next_directory(directory_page) != 0xffffffff,
            "full directory must link another directory");
    linked_pool.unpin_page(linked_file, 0, false);
    peaks[&linked_pool] = 0;
    vql::storage::HeapScan linked_scan(linked_pool, linked_file);
    std::size_t linked_rows = 0;
    while (linked_scan.next()) ++linked_rows;
    require(linked_rows == 682 && peaks[&linked_pool] <= 2 && pins[&linked_pool].empty(), "linked directory scan");
  } else if (name == "scan") {
    BufferPool pool(2, vql::storage::Policy::LRU);
    vql::storage::Catalog catalog(pool, directory);
    catalog.create_table("R", vql::algebra::Schema({{"a", vql::algebra::Type(vql::algebra::DataType::INT)}}));
    for (int i = 0; i < 22000; ++i) catalog.insert("R", integer_record(i));
    catalog.flush();
    peaks[&pool] = 0;
    vql::storage::HeapScan scan(pool, catalog.open_table("R"));
    std::size_t rows = 0;
    while (scan.next()) ++rows;
    require(rows == 22000 && scan.data_pages() >= 40, "scan of more than 20 B pages");
    require(peaks[&pool] <= 2 && pins[&pool].empty(), "scan holds more than two pages or leaks pins");
    result["data_pages"] = Json::UInt64(scan.data_pages());
    result["peak_pinned_pages"] = Json::UInt64(peaks[&pool]);
  } else if (name == "sort_example") {
    BufferPool pool(3, vql::storage::Policy::LRU);
    const auto file = pool.open_file(directory + "/sort-input.db");
    {
      vql::storage::TempFile writer(pool, file);
      for (int i = 151; i >= 0; --i) {
        auto record = integer_record(i);
        record.push_back(static_cast<char>(200)); record.push_back(0);
        record.insert(record.end(), 200, 'x');
        writer.append(record);
      }
    }
    pool.flush_all();
    require(pool.num_pages(file) == 8, "worked example needs exactly eight input pages");
    peaks[&pool] = 0;
    const auto before = pool.stats();
    auto input = std::make_unique<TemporaryInput>(pool, file,
        vql::algebra::Schema({{"R.a", vql::algebra::Type(vql::algebra::DataType::INT)},
                             {"R.p", vql::algebra::Type(vql::algebra::DataType::VARCHAR, 200)}}));
    const auto *input_view = input.get();
    vql::algebra::SortOperator sort(std::move(input), pool, {{0, true}}, 3);
    std::size_t count = 0;
    try {
      sort.open();
      while (auto row = sort.next()) {
        require(std::get<std::int32_t>((*row)[0]) == static_cast<std::int32_t>(count), "sort worked-example order");
        ++count;
      }
      sort.close();
    } catch (...) {
      sort.close();
      throw;
    }
    require(count == 152 && peaks[&pool] <= 3 && pins[&pool].empty(), "sort worked-example rows/budget/cleanup");
    result["counters"] = counter_json(sort.counters());
    result["input_counters"] = counter_json(input_view->counters());
    result["total_page_reads"] = Json::UInt64(pool.stats().reads - before.reads);
    result["total_page_writes"] = Json::UInt64(pool.stats().writes - before.writes);
    result["initial_runs"] = Json::UInt64(initial_runs);
    result["materialized_merges"] = Json::UInt64(merged_runs);
    result["peak_pinned_pages"] = Json::UInt64(peaks[&pool]);
    result["remaining_pinned_pages"] = Json::UInt64(pins[&pool].size());
  } else if (name == "estimator") {
    vql::query::CardinalityEstimator e;
    vql::query::ColumnStatistics did; did.num_values = 10000; did.ndv = 50;
    did.minimum = std::int32_t{1}; did.maximum = std::int32_t{50};
    vql::query::ColumnStatistics department; department.num_values = 50; department.ndv = 50;
    const auto s = e.equality_selectivity(10000, &did, std::int32_t{7});
    vql::query::ColumnStatistics age;
    age.num_values = 10000; age.ndv = 51;
    age.minimum = std::int32_t{20}; age.maximum = std::int32_t{70};
    vql::query::ColumnRef age_column{vql::query::NameWithSpan{"Emp", {}}, {"age", {}}, {},
        vql::algebra::Type(vql::algebra::DataType::INT), std::size_t{0}};
    vql::query::Condition range{vql::query::Comparison{age_column,
        vql::query::ComparisonOperator::GREATER_THAN, vql::query::Literal{std::int32_t{60}, {}}, {}}, {}};
    const auto range_fraction = e.condition_selectivity(range, {{"Emp", "age", 0, 10000, 4, &age}}, {});
    // Return every observation so one rounding defect cannot skip other formulas.
    result["equality_selectivity"] = s;
    result["equality_rows"] = Json::UInt64(e.output_rows(10000, s));
    result["range_selectivity"] = range_fraction;
    result["range_rows"] = Json::UInt64(e.output_rows(10000, range_fraction));
    result["and_rows"] = Json::UInt64(e.output_rows(10000, e.and_selectivity(s, range_fraction)));
    result["or_selectivity"] = e.or_selectivity(.2, .3);
    result["not_selectivity"] = e.not_selectivity(.2);
    result["join_rows"] = Json::UInt64(e.equality_join_rows(10000, &did, 50, &department));
    result["output_pages"] = Json::UInt64(e.output_pages(1000, 8));
  } else if (name == "costs") {
    vql::query::CostModel c(32);
    require(c.nested_loop_join(10, 100) == 110 && c.nested_loop_join(10, 400) == 410,
            "M4 DP pair costs");
    require(110 + c.nested_loop_join(20, 400) == 530, "M4 DP winning extension");
    require(410 + c.nested_loop_join(40, 100) == 650, "formula applied to alternative extension");
    // M4's printed 550 alternative is inconsistent: ceil(40/30) is 2, not 1.
    vql::query::CostModel three(3);
    require(three.sort_passes(8) == 3 && three.sort(8) == 40, "published cost-model sort formula");
    require(c.hash_join(100, 400) == 1500, "Grace hash cost");
  } else throw std::runtime_error("Unknown unit case " + name);
  result["case"] = name;
  if (name == "estimator") result["observation_only"] = true;
  else result["passed"] = true;
  return result;
}
static Json::Value hash_partitions(const std::string &directory, std::size_t frames) {
  BufferPool pool(frames, vql::storage::Policy::LRU);
  vql::storage::Catalog catalog(pool, directory);
  auto make_scan = [&](const std::string &name) {
    auto info = catalog.get_table(name);
    std::vector<vql::algebra::Column> columns;
    for (std::size_t i = 0; i < info.schema.size(); ++i)
      columns.push_back({name + "." + info.schema[i].name, info.schema[i].type});
    return std::make_unique<vql::algebra::SequentialOperator>(pool, catalog.open_table(name), vql::algebra::Schema(columns));
  };
  vql::algebra::HashJoinOperator join(make_scan("R"), make_scan("S"), {{0, 0}}, pool, frames);
  Json::Value result; result["partitions"] = Json::Value(Json::arrayValue);
  auto before = pool.stats();
  std::size_t rows = 0;
  join.open();
  const auto after_open = pool.stats();
  result["open_page_reads"] = Json::UInt64(after_open.reads - before.reads);
  result["open_page_writes"] = Json::UInt64(after_open.writes - before.writes);
  // open() has already prepared the first pair. Later pairs remain on disk.
  for (const auto &part : join.partitions_) {
    Json::Value item;
    item["left_pages"] = Json::UInt64(part.left ? pool.num_pages(*part.left) : 0);
    item["right_pages"] = Json::UInt64(part.right ? pool.num_pages(*part.right) : 0);
    result["partitions"].append(item);
  }
  std::set<std::size_t> fallback_partitions;
  if (join.fallback_ && join.current_partition_) fallback_partitions.insert(*join.current_partition_);
  while (join.next()) {
    ++rows;
    if (join.fallback_ && join.current_partition_) fallback_partitions.insert(*join.current_partition_);
  }
  join.close();
  result["rows"] = Json::UInt64(rows);
  result["fallback_partition_count"] = Json::UInt64(fallback_partitions.size());
  result["page_reads"] = Json::UInt64(pool.stats().reads - before.reads);
  result["page_writes"] = Json::UInt64(pool.stats().writes - before.writes);
  result["after_open_page_reads"] = Json::UInt64(pool.stats().reads - after_open.reads);
  result["after_open_page_writes"] = Json::UInt64(pool.stats().writes - after_open.writes);
  result["peak_pinned_pages"] = Json::UInt64(peaks[&pool]);
  require(pins[&pool].empty(), "hash join pins leaked");
  return result;
}
int main(int argc, char **argv) {
  try {
    if (argc < 3) throw std::runtime_error("unit CASE DIR | execute DB B PLAN normal|throw | statistics DB TABLE | hash DB B");
    Json::Value result;
    const std::string mode = argv[1];
    if (mode == "unit" && argc == 4) result = unit(argv[2], argv[3]);
    else if (mode == "execute" && argc == 6)
      result = observe(argv[2], std::stoul(argv[3]), read_json(argv[4]), std::string(argv[5]) == "throw");
    else if (mode == "hash" && argc == 4) result = hash_partitions(argv[2], std::stoul(argv[3]));
    else if (mode == "statistics" && argc == 4) {
      BufferPool pool(4, vql::storage::Policy::LRU);
      vql::storage::Catalog catalog(pool, argv[2]);
      auto bytes = catalog.get_statistics(argv[3]);
      if (bytes) {
        Json::CharReaderBuilder b;
        auto reader = std::unique_ptr<Json::CharReader>(b.newCharReader());
        std::string errors;
        require(reader->parse(bytes->data(), bytes->data() + bytes->size(), &result, &errors), errors);
      }
    } else throw std::runtime_error("Invalid probe arguments");
    Json::StreamWriterBuilder builder; builder["indentation"] = "";
    std::cout << Json::writeString(builder, result) << '\n';
    return 0;
  } catch (const std::exception &e) {
    std::cerr << e.what() << '\n'; return 1;
  }
}
